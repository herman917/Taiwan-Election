import json
import re
import time
from cec2026 import fetch_cec_area, fetch_url, get_cec_tree

TVBS_MAYOR_URL = 'https://news.tvbs.com.tw/events/2026election/json/2026/mayor.json'
TVBS_COUNCILOR_URL = 'https://news.tvbs.com.tw/events/2026election/json/2026/councilor.json'
UDN_MAYOR_FIRST_URL = 'https://udn.com/vote2026/api/votecounting_first'
UDN_MAYOR_URL = 'https://udn.com/vote2026/api/votecounting'
UDN_MEMBER_URL = 'https://udn.com/vote2026/api/votecounting_member'
UDN_REFERENDUM_URL = 'https://udn.com/vote2026/api/referendum'

_CACHE: dict[str, tuple[float, dict]] = {}
CACHE_TTL_SEC = 15


def _norm_city(name: str) -> str:
  return str(name or '').replace('台', '臺').strip()


def _norm_party(name: str) -> str:
  p = str(name or '').strip()
  if not p or p == '無黨籍及未經政黨推薦':
    return '無黨籍'
  return p


def _extract_y_code(sub_id_or_label: str) -> str:
  if '-' in str(sub_id_or_label):
    return str(sub_id_or_label).split('-')[-1].zfill(2)
  m = re.search(r'第\s*(\d+)\s*選', str(sub_id_or_label))
  return m.group(1).zfill(2) if m else ''


def _cached_fetch_json(key: str, url: str) -> dict | list | None:
  now = time.time()
  if key in _CACHE and (now - _CACHE[key][0]) < CACHE_TTL_SEC:
    return _CACHE[key][1]
  try:
    _, _, body = fetch_url(url, timeout=6)
    data = json.loads(body.decode('utf-8'))
    _CACHE[key] = (now, data)
    return data
  except Exception:
    return None


def _get_tvbs_mayor_map() -> dict[str, dict]:
  raw = _cached_fetch_json('tvbs_mayor', TVBS_MAYOR_URL)
  if not isinstance(raw, dict):
    return {}
  districts = (raw.get('voteCountingList') or [{}])[0].get('data', {}).get('byDistrict', [])
  out: dict[str, dict] = {}
  for d in districts:
    city = _norm_city(d.get('districtName', ''))
    cands = []
    for c in d.get('candidates', []):
      cands.append({
        'no': int(c.get('no') or 0),
        'name': str(c.get('profileName') or '').strip(),
        'party': _norm_party(c.get('partyName')),
        'votes': int(c.get('votes') or 0)
      })
    if city and cands:
      out[city] = {'seats': 1, 'openedBoxes': 0, 'totalBoxes': 0, 'candidates': cands}
  return out


def _get_tvbs_councilor_map() -> dict[tuple[str, str], dict]:
  raw = _cached_fetch_json('tvbs_councilor', TVBS_COUNCILOR_URL)
  if not isinstance(raw, dict):
    return {}
  districts = (raw.get('voteCountingList') or [{}])[0].get('data', {}).get('byDistrict', [])
  out: dict[tuple[str, str], dict] = {}
  for d in districts:
    city = _norm_city(d.get('districtName', ''))
    y_code = _extract_y_code(d.get('subDistrictId') or d.get('subDistrictName') or '')
    cands = []
    for c in d.get('candidates', []):
      cands.append({
        'no': int(c.get('no') or 0),
        'name': str(c.get('profileName') or '').strip(),
        'party': _norm_party(c.get('partyName')),
        'votes': int(c.get('votes') or 0)
      })
    if city and y_code and cands:
      out[(city, y_code)] = {'seats': 1, 'openedBoxes': 0, 'totalBoxes': 0, 'candidates': cands}
  return out


def _get_udn_mayor_map() -> dict[str, dict]:
  out: dict[str, dict] = {}
  for key, url in (('udn_first', UDN_MAYOR_FIRST_URL), ('udn_mayor', UDN_MAYOR_URL)):
    raw = _cached_fetch_json(key, url)
    if not isinstance(raw, dict):
      continue
    for _, item in raw.items():
      if not isinstance(item, dict):
        continue
      city = _norm_city(item.get('city', ''))
      station = item.get('station') or {}
      cands = []
      for c in item.get('candidate', []):
        votes = int(c.get('votes') or 0)
        if not votes and isinstance(c.get('list'), list):
          votes = max((int(src.get('votes') or 0) for src in c['list']), default=0)
        faction = c.get('faction') or {}
        cands.append({
          'no': int(c.get('number') or c.get('no') or 0),
          'name': str(c.get('name') or '').strip(),
          'party': _norm_party(faction.get('name') or c.get('party')),
          'votes': votes
        })
      if city and cands and sum(x['votes'] for x in cands) > 0:
        if city not in out or sum(x['votes'] for x in cands) > sum(x['votes'] for x in out[city]['candidates']):
          out[city] = {
            'seats': 1,
            'openedBoxes': int(station.get('active') or 0),
            'totalBoxes': int(station.get('total') or 0),
            'candidates': cands
          }
  return out


def _has_votes(area: dict | None) -> bool:
  if not area or not area.get('candidates'):
    return False
  return sum(int(c.get('votes') or 0) for c in area['candidates']) > 0


def fetch_best_area(category: str, k1: str, k2: str | None = None) -> dict:
  city = _norm_city(k1)

  # 先抓中選會基底資訊（以取得準確應選名額 seats 與投開票所進度 totalBoxes/openedBoxes）
  cec_data = None
  try:
    cec_data = fetch_cec_area(category, k1, k2)
  except Exception:
    cec_data = None

  if category == 'mayor':
    tvbs = _get_tvbs_mayor_map().get(city)
    if _has_votes(tvbs):
      return {
        'seats': cec_data['seats'] if cec_data else 1,
        'openedBoxes': cec_data['openedBoxes'] if cec_data else 0,
        'totalBoxes': cec_data['totalBoxes'] if cec_data else 0,
        'candidates': tvbs['candidates'],
        'sourceLabel': 'TVBS 即時報票'
      }

    udn = _get_udn_mayor_map().get(city)
    if _has_votes(udn):
      return {
        'seats': cec_data['seats'] if cec_data else 1,
        'openedBoxes': (cec_data['openedBoxes'] if cec_data and cec_data['openedBoxes'] else udn['openedBoxes']),
        'totalBoxes': (cec_data['totalBoxes'] if cec_data and cec_data['totalBoxes'] else udn['totalBoxes']),
        'candidates': udn['candidates'],
        'sourceLabel': '聯合報 UDN 快報'
      }

  elif category == 'councilor' and k2:
    y_code = _extract_y_code(k2)
    if y_code:
      tvbs = _get_tvbs_councilor_map().get((city, y_code))
      if _has_votes(tvbs):
        return {
          'seats': cec_data['seats'] if cec_data else 1,
          'openedBoxes': cec_data['openedBoxes'] if cec_data else 0,
          'totalBoxes': cec_data['totalBoxes'] if cec_data else 0,
          'candidates': tvbs['candidates'],
          'sourceLabel': 'TVBS 即時報票'
        }

  if cec_data:
    return {**cec_data, 'sourceLabel': '中選會官方'}

  raise RuntimeError(f'無法取得 {category} / {k1} / {k2} 的開票資料')


def check_any_live_source() -> dict:
  tvbs_ok = any(_has_votes(v) for v in _get_tvbs_mayor_map().values())
  udn_ok = bool(_get_udn_mayor_map())
  cec_ok = False
  try:
    cec_ok = bool(get_cec_tree().get('mayor'))
  except Exception:
    cec_ok = False
  return {
    'connected': tvbs_ok or udn_ok or cec_ok,
    'tvbs': tvbs_ok,
    'udn': udn_ok,
    'cec': cec_ok
  }


def get_mayor_leaders_summary() -> dict[str, dict]:
  tvbs_map = _get_tvbs_mayor_map()
  udn_map = _get_udn_mayor_map()
  summary: dict[str, dict] = {}
  all_cities = set(tvbs_map.keys()) | set(udn_map.keys())
  for city in all_cities:
    area = tvbs_map.get(city) if _has_votes(tvbs_map.get(city)) else udn_map.get(city)
    if not _has_votes(area):
      continue
    top = max(area['candidates'], key=lambda c: int(c.get('votes') or 0))
    if int(top.get('votes') or 0) > 0:
      summary[city] = {
        'name': top['name'],
        'party': top['party'],
        'votes': top['votes']
      }
  return summary


def fetch_referendum_live() -> list[dict]:
  raw = _cached_fetch_json('udn_referendum', UDN_REFERENDUM_URL)
  if not raw:
    return []
  items = raw if isinstance(raw, list) else [raw]
  out: list[dict] = []
  for item in items:
    if not isinstance(item, dict):
      continue
    num = str(item.get('number') or item.get('id') or '21')
    title_text = str(item.get('title') or '').strip()
    full_title = title_text if '第' in title_text else f'全國性公民投票第 {num} 案（{title_text}）'
    agree = int(item.get('agree') or item.get('agreeVotes') or 0)
    disagree = int(item.get('disagree') or item.get('disagreeVotes') or 0)
    total_votes = int(item.get('totalVotes') or (agree + disagree))
    elector_count = int(item.get('electorCount') or 0)
    out.append({
      'id': f'ref_{num}',
      'title': full_title,
      'topic': str(item.get('question') or item.get('topic') or ''),
      'openedBoxes': int(item.get('openedBoxes') or total_votes),
      'totalBoxes': int(item.get('totalBoxes') or elector_count or total_votes),
      'agreeVotes': agree,
      'disagreeVotes': disagree,
      'threshold': int(item.get('threshold') or 0),
      'turnoutRate': item.get('turnoutRate'),
      'sourceLabel': '聯合報 UDN 快報'
    })
  return out
