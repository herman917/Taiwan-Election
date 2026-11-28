import html as html_lib
import json
import re
import ssl
import time
import urllib.error
import urllib.request

CEC_BASE = 'https://vote.cec.gov.tw/2026-local/'
CEC_TREE_URL = f'{CEC_BASE}assets/def/tree-compiled.2026-local.min.json'

HEADERS = {
  'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
  'Accept': 'application/json, text/html, */*'
}

_TREE_CACHE: dict | None = None
_TREE_CACHE_TS: float = 0.0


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


def _node_name(node) -> str:
  if isinstance(node, list) and len(node) >= 3:
    return str(node[2])
  if isinstance(node, dict):
    return str(node.get('zh') or node.get('zh_alt') or '')
  return ''


def _extract_councilor_next_ids(city_node: dict) -> list[str]:
  for ov in city_node.get('overrides', []):
    cond = ov.get('conditions', {})
    if 'qbd0' in cond.get('ancestors', []):
      nxt = ov.get('mutations', {}).get('next')
      if isinstance(nxt, list):
        return nxt
  return []


def get_cec_tree(force: bool = False) -> dict:
  global _TREE_CACHE, _TREE_CACHE_TS
  if not force and _TREE_CACHE is not None and (time.time() - _TREE_CACHE_TS) < 3600:
    return _TREE_CACHE

  _, _, body = fetch_url(CEC_TREE_URL, timeout=12)
  raw = json.loads(body.decode('utf-8'))

  mayor: dict[str, str] = {}
  councilor: dict[str, dict[str, str]] = {}
  village: dict[str, dict[str, str]] = {}

  area_ids = raw.get('_AREAROOT', {}).get('next', [])
  for cid in area_ids:
    city_node = raw.get(cid)
    if not isinstance(city_node, dict):
      continue
    city_name = city_node.get('zh', '')
    c_code = str(city_node.get('serial', {}).get('c', '')).zfill(5)
    if not city_name or not c_code:
      continue

    # 1. 直轄市長 / 縣市長 (TC)
    mayor[city_name] = f'TC/{c_code}000000000000.html'

    # 2. 直轄市議員 / 縣市議員 (T1)
    dist_map: dict[str, str] = {}
    for qid in _extract_councilor_next_ids(city_node):
      qnode = raw.get(qid)
      if isinstance(qnode, list) and len(qnode) >= 3:
        y_code = str(qnode[2]).zfill(2)
        sub_names = [_node_name(raw.get(sub_id)) for sub_id in (qnode[3] if len(qnode) > 3 and isinstance(qnode[3], list) else [])]
        sub_names = [s for s in sub_names if s]
        label = f'第{y_code}選舉區（{"、".join(sub_names)}）' if sub_names else f'第{y_code}選舉區'
        dist_map[label] = f'T1/{c_code}{y_code}0000000000.html'
      elif isinstance(qnode, dict):
        y_code = str(qnode.get('serial', {}).get('y', '')).zfill(2)
        if y_code and y_code != '00':
          zh_name = qnode.get('zh') or f'第{y_code}選舉區'
          dist_map[zh_name] = f'T1/{c_code}{y_code}0000000000.html'
    if dist_map:
      councilor[city_name] = dist_map

    # 3. 高雄市里長 (TV, c=64000)
    if city_name == '高雄市':
      for did in city_node.get('next', []):
        dnode = raw.get(did)
        if not isinstance(dnode, list) or len(dnode) < 5:
          continue
        d_code = str(dnode[1]).zfill(3)
        d_name = str(dnode[2])
        li_map: dict[str, str] = {}
        for vid in dnode[4]:
          vnode = raw.get(vid)
          if isinstance(vnode, list) and len(vnode) >= 3:
            v_code = str(vnode[1]).zfill(3)
            v_name = str(vnode[2])
            li_map[v_name] = f'TV/{c_code}00{d_code}{v_code}0000.html'
        if li_map:
          village[d_name] = li_map

  _TREE_CACHE = {'mayor': mayor, 'councilor': councilor, 'village': village}
  _TREE_CACHE_TS = time.time()
  return _TREE_CACHE


def _strip_tags(text: str) -> str:
  cleaned = re.sub(r'<[^>]+>', '', text)
  return html_lib.unescape(cleaned).strip()


def parse_cec_result_html(html_text: str) -> dict:
  seats_m = re.search(r'應選人數:\s*(\d+)', html_text)
  seats = int(seats_m.group(1)) if seats_m else 1

  box_m = re.search(r'已送投票所數/總投票所數:\s*([\d,]+)\s*/\s*([\d,]+)', html_text)
  opened_boxes = int(box_m.group(1).replace(',', '')) if box_m else 0
  total_boxes = int(box_m.group(2).replace(',', '')) if box_m else 0

  tbody_m = re.search(r'<tbody>(.*?)</tbody>', html_text, flags=re.S | re.I)
  candidates = []
  if tbody_m:
    rows = re.findall(r'<tr[^>]*>(.*?)</tr>', tbody_m.group(1), flags=re.S | re.I)
    for row in rows:
      tds = re.findall(r'<td[^>]*>(.*?)</td>', row, flags=re.S | re.I)
      if len(tds) < 6:
        continue
      no_str = _strip_tags(tds[0])
      name = _strip_tags(tds[1])
      votes_str = _strip_tags(tds[3]).replace(',', '')
      party = _strip_tags(tds[5]) or '無黨籍'
      if party == '無黨籍及未經政黨推薦':
        party = '無黨籍'
      try:
        no = int(no_str)
      except ValueError:
        no = 0
      try:
        votes = int(votes_str)
      except ValueError:
        votes = 0
      if name:
        candidates.append({'no': no, 'name': name, 'party': party, 'votes': votes})

  return {
    'seats': seats,
    'openedBoxes': opened_boxes,
    'totalBoxes': total_boxes,
    'candidates': candidates
  }


def fetch_cec_area(category: str, k1: str, k2: str | None = None) -> dict:
  tree = get_cec_tree()
  cat_map = tree.get(category)
  if not cat_map:
    raise ValueError(f'不支援的選舉類別：{category}')

  if category == 'mayor':
    rel_path = cat_map.get(k1)
  else:
    sub = cat_map.get(k1, {})
    rel_path = sub.get(k2 or '')

  if not rel_path:
    raise KeyError(f'找不到選區：{category} / {k1} / {k2}')

  url = f'{CEC_BASE}zh-TW/{rel_path}'
  _, _, body = fetch_url(url, timeout=8)
  return parse_cec_result_html(body.decode('utf-8', errors='replace'))


def check_cec_2026_live() -> bool:
  try:
    tree = get_cec_tree()
    if not tree.get('mayor'):
      return False
    first_city = next(iter(tree['mayor']))
    data = fetch_cec_area('mayor', first_city)
    return bool(data.get('candidates'))
  except Exception:
    return False
