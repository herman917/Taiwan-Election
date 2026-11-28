import json
import time
from datetime import datetime
from pathlib import Path
import streamlit as st
import streamlit.components.v1 as components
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
    'entry_url': '',
    'mayor_url': '',
    'councilor_url': '',
    'village_url': '',
    'discover_msg': '',
    'valid_urls': [],
    'last_auto_check_ts': 0.0,
    'auto_check_status': '尚未檢測'
  }
  for k, v in defaults.items():
    if k not in st.session_state:
      st.session_state[k] = v


def run_auto_check() -> None:
  current_urls = {
    'mayor': st.session_state['mayor_url'].strip(),
    'councilor': st.session_state['councilor_url'].strip(),
    'village': st.session_state['village_url'].strip()
  }
  result = auto_check_cec(
    entry_url=st.session_state['entry_url'].strip(),
    current_urls=current_urls
  )
  st.session_state['last_auto_check_ts'] = time.time()
  now_str = datetime.now().strftime('%H:%M:%S')
  if result.get('connected'):
    sug = result.get('suggestions', {})
    if result.get('entryUrl') and not st.session_state['entry_url'].strip():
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


init_state()

# 新開啟程式或距離上次檢測滿 5 分鐘（300 秒）時自動檢查中選會即時 JSON
if time.time() - st.session_state['last_auto_check_ts'] >= 300:
  run_auto_check()

with st.sidebar:
  st.header('⚙️ 資料源設定（Streamlit 雲端代理）')
  mode_label = st.radio(
    '資料模式',
    ['內建模擬資料', '中選會即時 JSON'],
    index=0 if st.session_state['mode'] == 'mock' else 1
  )
  st.session_state['mode'] = 'mock' if mode_label == '內建模擬資料' else 'live'

  st.divider()
  st.subheader('🔍 自動嗅探中選會 JSON 路徑')
  st.session_state['entry_url'] = st.text_input(
    '中選會開票首頁網址',
    value=st.session_state['entry_url'],
    placeholder='https://vote2026.cec.gov.tw/'
  )
  if st.button('自動偵測 JSON 路徑', use_container_width=True):
    entry = st.session_state['entry_url'].strip()
    if not entry.startswith(('http://', 'https://')):
      st.warning('請輸入完整網址（含 http:// 或 https://）')
    else:
      with st.spinner('正在掃描頁面與 JS 檔案...'):
        try:
          result = discover_json_endpoints(entry)
          sug = result.get('suggestions', {})
          if sug.get('mayor'):
            st.session_state['mayor_url'] = sug['mayor']
          if sug.get('councilor'):
            st.session_state['councilor_url'] = sug['councilor']
          if sug.get('village'):
            st.session_state['village_url'] = sug['village']
          st.session_state['valid_urls'] = result.get('validUrls', [])
          st.session_state['discover_msg'] = f"已掃描 {result.get('scannedScripts', 0)} 支 JS，找到 {len(st.session_state['valid_urls'])} 個有效 JSON。"
        except Exception as e:
          st.session_state['discover_msg'] = f'探測失敗：{e}'

  if st.session_state['discover_msg']:
    st.info(st.session_state['discover_msg'])

  st.session_state['mayor_url'] = st.text_input('縣市長 JSON', value=st.session_state['mayor_url'])
  st.session_state['councilor_url'] = st.text_input('縣市議員 JSON', value=st.session_state['councilor_url'])
  st.session_state['village_url'] = st.text_input('高雄市里長 JSON', value=st.session_state['village_url'])

  if st.button('🔄 立即重新抓取雲端票數', use_container_width=True):
    st.rerun()

  st.divider()
  st.caption(f"自動檢測（每 5 分鐘）：{st.session_state['auto_check_status']}")
  if st.button('📡 立即檢測中選會連線', use_container_width=True):
    run_auto_check()
    st.rerun()

live_payload = {}
if st.session_state['mode'] == 'live':
  url_map = {
    'mayor': st.session_state['mayor_url'].strip(),
    'councilor': st.session_state['councilor_url'].strip(),
    'village': st.session_state['village_url'].strip()
  }
  for cat, target in url_map.items():
    if target.startswith(('http://', 'https://')):
      try:
        _, _, body = fetch_url(target, timeout=8)
        live_payload[cat] = json.loads(body.decode('utf-8'))
      except Exception as e:
        st.toast(f'{cat} 讀取失敗：{e}', icon='⚠️')

@st.cache_resource
def _online_sessions():
  return {}


def _get_online_count(ttl_sec: int = 120) -> int:
  import time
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
