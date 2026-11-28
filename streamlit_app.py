from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import time
from datetime import datetime
from pathlib import Path
import streamlit as st
import streamlit.components.v1 as components
from cec2026 import check_cec_2026_live, get_cec_tree
from media_sources import check_any_live_source, fetch_best_area, fetch_referendum_live
from proxy import auto_check_cec, discover_json_endpoints, fetch_url

st.set_page_config(
  page_title='2026 台灣選舉即時開票查詢',
  layout='wide',
  initial_sidebar_state='collapsed'
)

BASE_DIR = Path(__file__).resolve().parent


def init_state() -> None:
  defaults = {
    'mode': 'mock',
    'entry_url': 'https://vote.cec.gov.tw/2026-local/zh-TW/indexP.html',
    'mayor_url': '',
    'councilor_url': '',
    'village_url': '',
    'referendum_url': '',
    'councilor_city': '高雄市',
    'village_district': '楠梓區',
    'discover_msg': '',
    'valid_urls': [],
    'last_auto_check_ts': 0.0,
    'auto_check_status': '尚未檢測'
  }
  for k, v in defaults.items():
    if k not in st.session_state:
      st.session_state[k] = v


def run_auto_check() -> None:
  now_str = datetime.now().strftime('%H:%M:%S')
  st.session_state['last_auto_check_ts'] = time.time()

  live_status = check_any_live_source()
  if live_status.get('connected') or check_cec_2026_live():
    active = [name for flag, name in ((live_status.get('tvbs'), 'TVBS'), (live_status.get('udn'), '聯合報'), (live_status.get('cec'), '中選會')) if flag]
    st.session_state['mode'] = 'live'
    st.session_state['auto_check_status'] = f"✅ {now_str} 已測通（{' / '.join(active) or '中選會'}），自動切換即時模式"
    return

  current_urls = {
    'mayor': st.session_state['mayor_url'].strip(),
    'councilor': st.session_state['councilor_url'].strip(),
    'village': st.session_state['village_url'].strip()
  }
  result = auto_check_cec(
    entry_url=st.session_state['entry_url'].strip(),
    current_urls=current_urls
  )
  if result.get('connected'):
    sug = result.get('suggestions', {})
    if result.get('entryUrl'):
      st.session_state['entry_url'] = result['entryUrl']
    if sug.get('mayor'):
      st.session_state['mayor_url'] = sug['mayor']
    if sug.get('councilor'):
      st.session_state['councilor_url'] = sug['councilor']
    if sug.get('village'):
      st.session_state['village_url'] = sug['village']
    st.session_state['valid_urls'] = result.get('validUrls', [])
    st.session_state['mode'] = 'live'
    st.session_state['auto_check_status'] = f'✅ {now_str} 已測通並自動切換至即時模式'
  else:
    st.session_state['auto_check_status'] = f'⏳ {now_str} 尚未測通（每 5 分鐘自動重試）'


@st.cache_data(ttl=25, show_spinner=False)
def load_cec_2026_bundle(councilor_city: str, village_district: str) -> dict:
  tree = get_cec_tree()
  tasks: list[tuple[str, str, str | None]] = []

  for city in tree.get('mayor', {}):
    tasks.append(('mayor', city, None))
  for dist in tree.get('councilor', {}).get(councilor_city, {}):
    tasks.append(('councilor', councilor_city, dist))
  for li in tree.get('village', {}).get(village_district, {}):
    tasks.append(('village', village_district, li))

  bundle: dict = {
    'mayor': {},
    'councilor': {councilor_city: {}},
    'village': {village_district: {}},
    'referendum': fetch_referendum_live()
  }

  with ThreadPoolExecutor(max_workers=12) as pool:
    future_map = {pool.submit(fetch_best_area, cat, k1, k2): (cat, k1, k2) for cat, k1, k2 in tasks}
    for fut in as_completed(future_map):
      cat, k1, k2 = future_map[fut]
      try:
        res = fut.result()
        if cat == 'mayor':
          bundle['mayor'][k1] = res
        elif cat == 'councilor' and k2:
          bundle['councilor'][k1][k2] = res
        elif cat == 'village' and k2:
          bundle['village'][k1][k2] = res
      except Exception:
        continue

  return bundle


init_state()

if time.time() - st.session_state['last_auto_check_ts'] >= 300:
  run_auto_check()

with st.sidebar:
  st.header('⚙️ 資料源設定（Streamlit 雲端代理）')
  mode_label = st.radio(
    '資料模式',
    ['內建模擬資料', '即時模式'],
    index=0 if st.session_state['mode'] == 'mock' else 1
  )
  st.session_state['mode'] = 'mock' if mode_label == '內建模擬資料' else 'live'

  if st.session_state['mode'] == 'live':
    try:
      tree = get_cec_tree()
      six_top = ['臺北市', '新北市', '桃園市', '臺中市', '臺南市', '高雄市']
      cities = sorted(tree.get('councilor', {}).keys(), key=lambda c: six_top.index(c) if c in six_top else 999)
      dists = list(tree.get('village', {}).keys())
      if cities:
        idx_c = cities.index(st.session_state['councilor_city']) if st.session_state['councilor_city'] in cities else 0
        st.session_state['councilor_city'] = st.selectbox('即時議員縣市（雲端預載）', cities, index=idx_c)
      if dists:
        idx_d = dists.index(st.session_state['village_district']) if st.session_state['village_district'] in dists else 0
        st.session_state['village_district'] = st.selectbox('即時高雄市里長行政區（雲端預載）', dists, index=idx_d)
    except Exception:
      pass

  st.divider()
  st.caption(f"自動檢測（每 5 分鐘）：{st.session_state['auto_check_status']}")
  if st.button('🔄 立即重新抓取雲端票數', use_container_width=True):
    load_cec_2026_bundle.clear()
    st.rerun()
  if st.button('📡 立即檢測中選會連線', use_container_width=True):
    run_auto_check()
    st.rerun()

  with st.expander('進階：自訂 JSON 網址'):
    st.session_state['entry_url'] = st.text_input(
      '中選會開票首頁網址',
      value=st.session_state['entry_url']
    )
    if st.button('自動偵測 JSON 路徑', use_container_width=True):
      entry = st.session_state['entry_url'].strip()
      if entry.startswith(('http://', 'https://')):
        result = discover_json_endpoints(entry)
        sug = result.get('suggestions', {})
        if sug.get('mayor'):
          st.session_state['mayor_url'] = sug['mayor']
        if sug.get('councilor'):
          st.session_state['councilor_url'] = sug['councilor']
        if sug.get('village'):
          st.session_state['village_url'] = sug['village']
        if sug.get('referendum'):
          st.session_state['referendum_url'] = sug['referendum']
        st.session_state['discover_msg'] = f"找到 {len(result.get('validUrls', []))} 個有效 JSON。"
    st.session_state['mayor_url'] = st.text_input('縣市長 JSON', value=st.session_state['mayor_url'])
    st.session_state['councilor_url'] = st.text_input('縣市議員 JSON', value=st.session_state['councilor_url'])
    st.session_state['village_url'] = st.text_input('高雄市里長 JSON', value=st.session_state['village_url'])
    st.session_state['referendum_url'] = st.text_input('公投 JSON', value=st.session_state['referendum_url'])

live_payload = {}
if st.session_state['mode'] == 'live':
  custom_map = {
    'mayor': st.session_state['mayor_url'].strip(),
    'councilor': st.session_state['councilor_url'].strip(),
    'village': st.session_state['village_url'].strip(),
    'referendum': st.session_state['referendum_url'].strip()
  }
  if any(v.startswith(('http://', 'https://')) for v in custom_map.values()):
    for cat, target in custom_map.items():
      if target.startswith(('http://', 'https://')):
        try:
          _, _, body = fetch_url(target, timeout=8)
          live_payload[cat] = json.loads(body.decode('utf-8'))
        except Exception as e:
          st.toast(f'{cat} 讀取失敗：{e}', icon='⚠️')
  else:
    try:
      live_payload = load_cec_2026_bundle(
        st.session_state['councilor_city'],
        st.session_state['village_district']
      )
    except Exception as e:
      st.toast(f'中選會即時資料抓取失敗：{e}', icon='⚠️')


@st.cache_resource
def _online_sessions():
  return {}


def _get_online_count(ttl_sec: int = 120) -> int:
  sessions = _online_sessions()
  now = time.time()
  try:
    from streamlit.runtime.scriptrunner import get_script_run_ctx
    ctx = get_script_run_ctx()
    sid = ctx.session_id if ctx else None
  except Exception:
    sid = None
  if sid:
    sessions[sid] = now
  for k in [k for k, ts in list(sessions.items()) if now - ts > ttl_sec]:
    sessions.pop(k, None)
  return max(1, len(sessions))


online_n = _get_online_count()
html_content = (BASE_DIR / 'index.html').read_text(encoding='utf-8')
inject_script = f"""
<script>
  window.__STREAMLIT_ENV__ = true;
  window.__STREAMLIT_MODE__ = {json.dumps(st.session_state['mode'])};
  window.__STREAMLIT_LIVE_DATA__ = {json.dumps(live_payload, ensure_ascii=False)};
  window.__STREAMLIT_ONLINE_COUNT__ = {online_n};
</script>
"""
html_content = html_content.replace('<script>', f'{inject_script}\n  <script>', 1)

components.html(html_content, height=920, scrolling=True)
