import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from cec2026 import check_cec_2026_live, fetch_cec_area, get_cec_tree
from media_sources import check_any_live_source, fetch_best_area, fetch_referendum_live, get_mayor_leaders_summary

BASE_DIR = Path(__file__).resolve().parent
HOST = '127.0.0.1'
PORT = int(os.environ.get('PORT', '8765'))

HEADERS = {
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
  'Accept': 'application/json, text/html, application/javascript, */*'
}


def fetch_url(url: str, timeout: int = 8) -> tuple[int, str, bytes]:
  req = urllib.request.Request(url, headers=HEADERS)
  try:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
      content_type = resp.headers.get('Content-Type', 'application/octet-stream')
      return resp.status, content_type, resp.read()
  except urllib.error.URLError as e:
    if isinstance(e.reason, ssl.SSLCertVerificationError) or 'CERTIFICATE_VERIFY_FAILED' in str(e.reason):
      ctx = ssl._create_unverified_context()
      with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        content_type = resp.headers.get('Content-Type', 'application/octet-stream')
        return resp.status, content_type, resp.read()
    raise


def is_valid_json_url(url: str) -> bool:
  try:
    status, _, body = fetch_url(url, timeout=4)
    if status != 200:
      return False
    json.loads(body.decode('utf-8'))
    return True
  except Exception:
    return False


def classify_suggestions(urls: list[str]) -> dict[str, str]:
  suggestions = {'mayor': '', 'councilor': '', 'village': '', 'referendum': ''}
  for u in urls:
    low = u.lower()
    if not suggestions['mayor'] and any(k in low for k in ('mayor', 't1', 'c1', 'city')):
      suggestions['mayor'] = u
    elif not suggestions['councilor'] and any(k in low for k in ('councilor', 'council', 't2', 'c2')):
      suggestions['councilor'] = u
    elif not suggestions['village'] and any(k in low for k in ('village', 'chief', 't3', 'c3', 'kaohsiung')):
      suggestions['village'] = u
    elif not suggestions['referendum'] and any(k in low for k in ('referendum', 'ref', '公投')):
      suggestions['referendum'] = u
  return suggestions


def discover_json_endpoints(entry_url: str) -> dict:
  _, _, html_bytes = fetch_url(entry_url, timeout=10)
  html = html_bytes.decode('utf-8', errors='replace')

  # 1. 收集 HTML 與外部 JS 中的 .json 路徑
  raw_json_refs = set(re.findall(r'''['"]([^'"\s<>]+\.json(?:\?[^'"\s<>]*)?)['"]''', html))
  script_srcs = re.findall(r'''<script[^>]+src=['"]([^'"]+)['"]''', html, flags=re.IGNORECASE)

  prioritized_scripts = sorted(
    [urllib.parse.urljoin(entry_url, s) for s in script_srcs],
    key=lambda s: (0 if any(k in s.lower() for k in ('app', 'main', 'index', 'chunk')) else 1)
  )[:8]

  scanned_scripts = []
  for js_url in prioritized_scripts:
    try:
      _, _, js_bytes = fetch_url(js_url, timeout=6)
      js_text = js_bytes.decode('utf-8', errors='replace')
      scanned_scripts.append(js_url)
      found_in_js = re.findall(r'''['"]([^'"\s<>]+\.json(?:\?[^'"\s<>]*)?)['"]''', js_text)
      raw_json_refs.update(found_in_js)
    except Exception:
      continue

  # 2. 加入常見中選會/選務靜態路徑作為備援探測
  fallback_paths = [
    'json/T1.json', 'json/T2.json', 'json/T3.json',
    'data/T1.json', 'data/T2.json', 'data/T3.json',
    'data/mayor.json', 'data/councilor.json', 'data/village.json'
  ]
  candidates = []
  seen = set()
  for ref in list(raw_json_refs) + fallback_paths:
    if ref.startswith('data:') or '{' in ref or '${' in ref:
      continue
    abs_url = urllib.parse.urljoin(entry_url, ref)
    if abs_url.startswith(('http://', 'https://')) and abs_url not in seen:
      seen.add(abs_url)
      candidates.append(abs_url)

  valid_urls = [u for u in candidates[:30] if is_valid_json_url(u)]
  return {
    'entryUrl': entry_url,
    'scannedScripts': len(scanned_scripts),
    'validUrls': valid_urls,
    'suggestions': classify_suggestions(valid_urls)
  }


DEFAULT_CEC_ENTRIES = [
  'https://vote.cec.gov.tw/2026-local/zh-TW/indexP.html',
  'https://vote.cec.gov.tw/',
  'https://www.cec.gov.tw/'
]


def _extract_cec_sublinks(entry_url: str) -> list[str]:
  try:
    _, _, html_bytes = fetch_url(entry_url, timeout=6)
    html = html_bytes.decode('utf-8', errors='replace')
    links = re.findall(r'''href=['"](https?://[^'"]*cec\.gov\.tw[^'"]*)['"]''', html, flags=re.IGNORECASE)
    return [u for u in links if any(k in u.lower() for k in ('vote', '2026', 'result', 'election'))][:4]
  except Exception:
    return []


def auto_check_cec(entry_url: str = '', current_urls: dict | None = None) -> dict:
  current_urls = current_urls or {}
  valid_configured = {}
  for k in ('mayor', 'councilor', 'village'):
    u = (current_urls.get(k) or '').strip()
    if u.startswith(('http://', 'https://')) and is_valid_json_url(u):
      valid_configured[k] = u

  if valid_configured:
    return {
      'connected': True,
      'source': 'configured',
      'entryUrl': entry_url,
      'validUrls': list(valid_configured.values()),
      'suggestions': {
        'mayor': valid_configured.get('mayor', ''),
        'councilor': valid_configured.get('councilor', ''),
        'village': valid_configured.get('village', '')
      }
    }

  live_status = check_any_live_source()
  if live_status.get('connected') or check_cec_2026_live():
    return {
      'connected': True,
      'source': 'media_cec',
      'sources': live_status,
      'entryUrl': 'https://vote.cec.gov.tw/2026-local/zh-TW/indexP.html',
      'validUrls': ['/api/cec2026/tree'],
      'suggestions': {
        'mayor': '/api/cec2026/area?category=mayor',
        'councilor': '/api/cec2026/area?category=councilor',
        'village': '/api/cec2026/area?category=village',
        'referendum': '/api/cec2026/referendum'
      }
    }

  entries = [entry_url] if entry_url.startswith(('http://', 'https://')) else list(DEFAULT_CEC_ENTRIES)
  if 'https://www.cec.gov.tw/' in entries:
    for sub in _extract_cec_sublinks('https://www.cec.gov.tw/'):
      if sub not in entries:
        entries.insert(0, sub)

  for candidate_entry in entries:
    try:
      res = discover_json_endpoints(candidate_entry)
      if res.get('validUrls'):
        return {
          'connected': True,
          'source': 'discovered',
          'entryUrl': candidate_entry,
          'validUrls': res['validUrls'],
          'suggestions': res['suggestions']
        }
    except Exception:
      continue

  return {
    'connected': False,
    'source': 'none',
    'entryUrl': entry_url,
    'validUrls': [],
    'suggestions': {'mayor': '', 'councilor': '', 'village': ''}
  }


class ElectionProxyHandler(BaseHTTPRequestHandler):
  def _send_json(self, status: int, payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    self.send_response(status)
    self.send_header('Content-Type', 'application/json; charset=utf-8')
    self.send_header('Access-Control-Allow-Origin', '*')
    self.send_header('Cache-Control', 'no-store')
    self.send_header('Content-Length', str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def do_GET(self) -> None:
    parsed = urllib.parse.urlparse(self.path)

    if parsed.path in ('/', '/index.html'):
      html_file = BASE_DIR / 'index.html'
      if not html_file.exists():
        self.send_error(404, 'index.html not found')
        return
      content = html_file.read_bytes()
      self.send_response(200)
      self.send_header('Content-Type', 'text/html; charset=utf-8')
      self.send_header('Content-Length', str(len(content)))
      self.end_headers()
      self.wfile.write(content)
      return

    if parsed.path == '/api/proxy':
      qs = urllib.parse.parse_qs(parsed.query)
      target = (qs.get('url') or [''])[0].strip()
      if not target.startswith(('http://', 'https://')):
        self._send_json(400, {'error': '無效的目標網址，僅支援 http/https'})
        return
      try:
        status, content_type, body = fetch_url(target, timeout=10)
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
      except urllib.error.HTTPError as e:
        self._send_json(e.code, {'error': f'目標伺服器回應 HTTP {e.code}'})
      except Exception as e:
        self._send_json(502, {'error': f'代理請求失敗: {e}'})
      return

    if parsed.path == '/api/discover':
      qs = urllib.parse.parse_qs(parsed.query)
      entry = (qs.get('entry') or [''])[0].strip()
      if not entry.startswith(('http://', 'https://')):
        self._send_json(400, {'error': '請輸入完整的中選會開票網頁網址（含 http:// 或 https://）'})
        return
      try:
        result = discover_json_endpoints(entry)
        self._send_json(200, result)
      except Exception as e:
        self._send_json(502, {'error': f'解析開票網頁失敗: {e}'})
      return

    if parsed.path == '/api/auto-check':
      qs = urllib.parse.parse_qs(parsed.query)
      entry = (qs.get('entry') or [''])[0].strip()
      current_urls = {
        'mayor': (qs.get('mayor') or [''])[0].strip(),
        'councilor': (qs.get('councilor') or [''])[0].strip(),
        'village': (qs.get('village') or [''])[0].strip()
      }
      result = auto_check_cec(entry_url=entry, current_urls=current_urls)
      self._send_json(200, result)
      return

    if parsed.path == '/api/cec2026/tree':
      try:
        self._send_json(200, get_cec_tree())
      except Exception as e:
        self._send_json(502, {'error': f'取得中選會選區目錄失敗: {e}'})
      return

    if parsed.path == '/api/cec2026/mayor-summary':
      try:
        self._send_json(200, get_mayor_leaders_summary())
      except Exception as e:
        self._send_json(502, {'error': f'取得縣市長領先政黨摘要失敗: {e}'})
      return

    if parsed.path == '/api/cec2026/referendum':
      try:
        self._send_json(200, fetch_referendum_live())
      except Exception as e:
        self._send_json(502, {'error': f'取得公投即時資料失敗: {e}'})
      return

    if parsed.path == '/api/cec2026/area':
      qs = urllib.parse.parse_qs(parsed.query)
      category = (qs.get('category') or [''])[0].strip()
      k1 = (qs.get('k1') or [''])[0].strip()
      k2 = (qs.get('k2') or [''])[0].strip() or None
      try:
        self._send_json(200, fetch_best_area(category, k1, k2))
      except Exception as e:
        self._send_json(502, {'error': f'取得即時票數失敗: {e}'})
      return

    self.send_error(404, 'Not Found')

  def log_message(self, format: str, *args) -> None:
    print(f'[Proxy] {self.address_string()} - {format % args}')


if __name__ == '__main__':
  server = ThreadingHTTPServer((HOST, PORT), ElectionProxyHandler)
  print(f'2026 選舉開票查詢 Proxy 已啟動：http://{HOST}:{PORT}')
  print('按 Ctrl+C 可停止伺服器')
  try:
    server.serve_forever()
  except KeyboardInterrupt:
    print('\n已停止伺服器')
