"""내 정원, 식물별 관리 기록과 AI 관찰 화면."""
import json
import os
from pathlib import Path
import sqlite3
import streamlit as st
from plant_care.constants import CARE_TYPES, OUTCOMES
from plant_care.store_factory import create_store, discard_cached_store, personal_mode
from plant_care.auth_ui import require_account, logout
from plant_care.private_media import download
from plant_care.media import PHOTO_UPLOAD_TYPES
from plant_care.cloud_store import CloudError, CloudPlantStore
from plant_care.storage import PlantStore
from plant_care.snapshot import TABLES
from plant_care.data_ui import data_tools
from plant_care.ai_ui import render_analysis
from plant_care.comparison_ui import comparison_screen
from plant_care.insight_ui import partner_note
from plant_care.care_ui import render_records, open_care, suggestion_card
from plant_care import ui
from plant_care.schedule_ui import garden_schedule_summary, render_schedules

APP_ROOT = Path(__file__).resolve().parent
DATA_ROOT = Path(os.environ.get("PLANT_CARE_DATA_DIR", str(APP_ROOT / "data")))
st.set_page_config(page_title="내 식물 기록 · 내 정원", page_icon="🌿", layout="wide", initial_sidebar_state="collapsed")
ui.style()

# Cloud hot reload can briefly keep old imported store classes. Wait for a cold
# restart before reading/writing the extended snapshot rather than mixing versions.
if not all(callable(getattr(cls, 'add_schedule', None)) and callable(getattr(cls, 'set_auto_ai', None))
           and callable(getattr(cls, 'delete_plant', None))
           for cls in (PlantStore, CloudPlantStore)) or 'care_schedules' not in TABLES:
    st.warning('업데이트 적용을 위한 재시작이 필요해요. 앱 관리자가 재시작한 뒤 다시 접속해 주세요.')
    st.stop()


def refresh_team_records():
    discard_cached_store(st.session_state)


try:
    settings = st.secrets.to_dict()
except (FileNotFoundError, st.errors.StreamlitSecretNotFoundError):
    settings = {}
account, auth_client = require_account(settings) if personal_mode(settings) else (None, None)
try:
    store = create_store(DATA_ROOT, settings, session=st.session_state, auth=account)
    plants = store.list_plants()
except (CloudError, OSError, sqlite3.Error) as error:
    st.error(str(error) if isinstance(error, CloudError) else '기록 저장소에 연결하지 못했어요.')
    st.button('저장소 다시 연결', on_click=refresh_team_records)
    st.stop()
plant_by_id = {plant["id"]: plant for plant in plants}
if "_select_after_save" in st.session_state:
    ui.navigate(st.session_state.pop("_select_after_save"))
if "selected_plant" not in st.session_state:
    st.session_state["selected_plant"] = -1
if st.session_state["selected_plant"] not in [-1, *plant_by_id]:
    st.session_state["selected_plant"] = -1
if '_open_ai_after_save' in st.session_state:
    plant_to_open = st.session_state.pop('_open_ai_after_save')
    if plant_to_open in plant_by_id:
        st.session_state[f'plant_tabs_{plant_to_open}'] = 'AI 분석'
with st.sidebar:
    st.html('<div class="eyebrow">A LITTLE GREEN, EVERY DAY</div><div class="sidebar-brand">내 식물 기록</div><div class="sidebar-note">함께 자라는 나의 작은 정원</div>')
    selected_id = st.selectbox("정원의 식물", options=[-1, *plant_by_id],
        format_func=lambda value: "전체 정원" if value == -1 else plant_by_id[value]["name"],
        key="selected_plant", on_change=ui.select_garden_plant)
    st.caption(f"함께 키우는 식물 {len(plants)}개")
    if account:
        st.text(account.email)
        st.button('로그아웃', key='account_logout', on_click=logout, args=(auth_client, account), width='stretch')
    if store.backend == 'supabase':
        st.button('내 기록 새로고침' if account else '팀 기록 새로고침', key='refresh_team_records', on_click=refresh_team_records, width='stretch')
        st.caption('다른 기기에서 저장한 내 기록을 확인하려면 눌러 주세요.' if account else '다른 팀원의 최신 기록을 바로 확인하려면 눌러 주세요.')
    data_tools(store, on_refresh=refresh_team_records)
    st.html('<div class="sidebar-footer">PLANT JOURNAL<br>오늘의 작은 변화를 남겨보세요.</div>')
with st.container(key="top_nav"):
    st.html(APP_ROOT / "assets" / "navigation.html", unsafe_allow_javascript=True)
if notice := st.session_state.pop("_notice", None):
    st.success(notice)
if warning := st.session_state.pop("_warning", None):
    st.warning(warning)

def register_plant():
    if st.session_state.pop("_reset_registration", False):
        for key in ("plant_name", "plant_species", "plant_location", "plant_notes"):
            st.session_state[key] = ""
        st.session_state["plant_auto_ai"] = False
        st.session_state["_registration_photo_generation"] = st.session_state.get("_registration_photo_generation", 0) + 1
    with st.container(key="registration_workspace"):
        st.html('<section class="registration-intro" aria-label="새 식물 등록 안내">'
                '<span class="registration-label">새로운 초록과의 첫 만남</span>'
                '<h1>새로운 초록을 들여요</h1>'
                '<p>이름을 정하고, 이 식물만의 이야기를 시작해 보세요.</p>'
                '<div class="registration-hint">이름만 있어도 등록할 수 있어요. 나머지는 선택이에요.</div></section>')
        with st.form("register_plant"):
            left, right = st.columns([1.15, 1], gap="large")
            with left, st.container(key="registration_identity"):
                st.html('<div class="registration-section"><h3>어떤 식물인가요?</h3>'
                        '<p>편하게 부를 이름부터 정해 주세요.</p></div>')
                name = st.text_input("식물 이름 *", max_chars=100, placeholder="예: 우리 집 몬스테라", key="plant_name")
                species = st.text_input("종류 · 선택", max_chars=100, placeholder="모르면 비워 두어도 괜찮아요", key="plant_species")
                location = st.text_input("키우는 장소 · 선택", max_chars=200, placeholder="예: 거실 창가, 책상 옆", key="plant_location")
            with right, st.container(key="registration_photo"):
                st.html('<div class="registration-section"><h3>첫 모습을 남겨요</h3>'
                        '<p>사진이 있으면 내 정원에서 찾기 쉬워요.</p></div>')
                photo = st.file_uploader("식물 사진 · 선택", type=PHOTO_UPLOAD_TYPES, max_upload_size=10,
                                         key=f"plant_photo_{st.session_state.get('_registration_photo_generation', 0)}")
                st.caption('잎과 화분이 함께 보이는 사진을 골라 주세요. 사진 없이도 등록할 수 있어요.')
                st.html('<div class="registration-photo-note">등록한 사진은 이 식물의 대표 사진으로 사용해요.<br>'
                        '사진을 올리는 것만으로 AI 분석을 요청하지 않아요.</div>')
            with st.expander("처음 상태와 메모 · 선택"):
                notes = st.text_area("처음 상태와 메모", max_chars=3000,
                                     placeholder="처음 만난 날, 잎의 모습, 기억하고 싶은 내용을 적어 주세요.", key="plant_notes")
            st.html('<div class="registration-section"><h3>AI와 함께 키우기</h3>'
                    '<p>관리 기록을 남길 때 AI가 자동으로 살펴볼지 선택해 주세요.</p></div>')
            from plant_care.ai_ui import api_key
            auto_ai_available = bool(api_key())
            auto_ai_enabled = st.checkbox('새 관리 기록마다 Google Gemini 자동 관찰', value=False,
                                          key='plant_auto_ai', disabled=not auto_ai_available)
            st.caption('켜두면 이 식물의 정보·최근 기록·이전 제안과 새 사진이 있을 때 이전 사진 최대 3장(총 최대 4장)이 기록 저장 때마다 Google Gemini로 전송돼요. '
                       'AI 사용량이 발생하며 결제 설정에 따라 과금될 수 있어요. 나중에 식물의 관리 기록 화면에서 바꿀 수 있어요.')
            if not auto_ai_available:
                st.caption('AI 분석 연결이 준비되면 자동 관찰을 선택할 수 있어요.')
            with st.container(key="registration_submit"):
                st.caption('등록하면 식물 상세 화면으로 이동해요. 그곳에서 관리 기록과 케어 일정을 시작할 수 있어요.')
                register = st.form_submit_button("식물 등록", type="primary", width="stretch")
    if register:
        try:
            new_id = store.add_plant(name=name, species=species, location=location, notes=notes,
                                     photo=photo.getvalue() if photo is not None else None,
                                     auto_ai_enabled=auto_ai_enabled)
        except ValueError as error:
            st.error(str(error))
        except CloudError as error:
            st.error(str(error))
        except (OSError, sqlite3.Error):
            st.error("식물을 저장하지 못했어요. 저장 폴더와 디스크 공간을 확인해 주세요.")
        else:
            st.session_state["_select_after_save"] = new_id
            st.session_state["_reset_registration"] = True
            st.session_state["_notice"] = "식물을 등록했어요. 첫 관리 기록을 남겨보세요."
            st.rerun()

def garden():
    records = {p["id"]: store.list_logs(p["id"]) for p in plants}
    analyses = {p["id"]: store.list_analyses(p["id"]) for p in plants}
    ui.hero(len(plants), sum(map(len, records.values())), sum(map(len, analyses.values())))
    with st.container(key="home_actions"):
        today, guide = st.columns([1.6, 1], gap="medium")
        with today, st.container(border=True, key="home_today"):
            garden_schedule_summary(store)
            followups = [(p, s) for p in plants for s in store.list_suggestions(p['id'])
                         if s['execution'] and not s['observations']]
            if followups:
                with st.expander(f"관리 후 변화도 확인해 주세요 · {len(followups)}건"):
                    for plant, suggestion in followups[:3]:
                        st.write(plant['name'])
                        st.button("관리 후 변화 남기기", key=f"home_followup_{suggestion['id']}", width="stretch",
                                  on_click=ui.start_record, args=(plant['id'], suggestion['id'], "실행 후 경과"))
        with guide, st.container(border=True, key="home_guide"):
            st.html('<div class="home-guide-label">작은 관찰, 함께하는 AI</div>'
                    '<h3>오늘 모습이 궁금한가요?</h3>'
                    '<p>사진과 쌓인 기록을 바탕으로<br>다음에 확인할 일을 함께 찾아요.</p>')
            if plants:
                st.button("내 식물 AI로 살펴보기", key="home_ai", width="stretch",
                          on_click=ui.open_tab, args=(plants[0]['id'], 'AI 분석'))
                st.caption(f"{plants[0]['name']} · 분석 화면에서 식물 상태를 입력해 주세요.")
            else:
                st.button("예시로 먼저 둘러보기", key="home_demo", width="stretch", on_click=ui.navigate, args=(-2,))
    with st.container(key="home_collection"):
        with st.container(key="home_collection_heading"):
            title, action = st.columns([3, 1], vertical_alignment="center")
            with title:
                st.subheader("나의 식물")
                st.caption("함께 쌓아가는 초록의 기록")
            with action:
                st.button("＋ 식물 등록", key="garden_add", width="stretch", on_click=ui.navigate, args=(0,))
        if not plants:
            st.html('<div class="home-empty"><h3>첫 번째 초록을 만나보세요</h3>'
                    '<p>식물을 등록하고 사진과 오늘의 관찰을 남겨보세요.</p></div>')
        for start in range(0, len(plants), 3):
            for plant, slot in zip(plants[start:start + 3], st.columns(3, gap="medium")):
                with slot:
                    ui.plant_card(store, plant, records[plant["id"]], analyses[plant["id"]])

@st.dialog('식물과 모든 데이터 삭제', width='small', dismissible=False)
def confirm_plant_deletion(plant, logs, analyses, schedules):
    plant_id = plant['id']
    st.write(f"**{plant['name']}**을(를) 삭제하시겠습니까?")
    st.caption(f"대표 사진, 관리 기록 {len(logs)}건, AI 분석 {len(analyses)}건, 케어 일정 {len(schedules)}건과 연결된 제안·사진이 함께 삭제됩니다. 되돌릴 수 없어요.")
    typed = st.text_input('확인을 위해 식물 이름을 입력해 주세요', key=f'delete_plant_name_{plant_id}')
    cancel, confirm = st.columns(2, gap='small')
    if cancel.button('취소', key=f'delete_plant_cancel_{plant_id}', width='stretch'):
        st.session_state.pop(f'delete_plant_pending_{plant_id}', None)
        st.rerun()
    if confirm.button('식물 삭제', key=f'delete_plant_confirm_{plant_id}', type='primary', width='stretch',
                      disabled=typed.strip() != plant['name']):
        try:
            store.delete_plant(plant_id)
        except ValueError as error:
            st.error(str(error))
        except (OSError, sqlite3.Error):
            st.error('식물을 삭제하지 못했어요. 새로고침해 저장 상태를 확인해 주세요.')
        else:
            st.session_state.pop(f'delete_plant_pending_{plant_id}', None)
            st.session_state.pop(f'delete_plant_name_{plant_id}', None)
            ui.navigate(-1)
            st.session_state['_notice'] = f"{plant['name']}과(와) 연결된 데이터를 삭제했어요."
            refresh_team_records()
            st.rerun()


def plant_detail(plant):
    if target := st.session_state.pop(f"care_after_save_{plant['id']}", None):
        open_care(plant["id"], *target)
    st.button("← 내 정원", key="back_to_garden", type="tertiary", on_click=ui.navigate, args=(-1,))
    ui.detail_hero(store, plant)
    with st.expander('식물 종류 수정'):
        st.caption('확실하지 않다면 “피라칸다속 추정”처럼 적어 주세요. 다음 AI 관찰부터 이 정보를 참고하며, 기존 분석은 바뀌지 않아요.')
        with st.form(f"edit_species_{plant['id']}"):
            species = st.text_input('식물 종류', value=plant['species'], max_chars=100,
                                    key=f"edit_species_value_{plant['id']}")
            save_species = st.form_submit_button('종류 저장')
        if save_species:
            try:
                store.update_plant_species(plant['id'], species)
            except (ValueError, CloudError) as error:
                st.error(str(error))
            except (OSError, sqlite3.Error):
                st.error('식물 종류를 저장하지 못했어요. 새로고침해 상태를 확인해 주세요.')
            else:
                st.session_state['_notice'] = '식물 종류를 저장했어요. 다음 AI 관찰부터 참고해요.'
                refresh_team_records()
                st.rerun()
    with st.container(key="detail_actions"):
        actions = st.columns(2, gap="small")
        actions[0].button("오늘 상태 남기기", key="detail_record", width="stretch", type="primary", on_click=ui.start_record, args=(plant['id'],))
        actions[1].button("AI로 살펴보기", key="detail_ai", width="stretch", on_click=ui.open_tab, args=(plant['id'], "AI 분석"))
    logs = store.list_logs(plant["id"])
    analyses = store.list_analyses(plant["id"])
    with st.container(key="detail_workspace"):
        overview, care, ai, schedules = st.tabs(["한눈에 보기", "관리 기록", "AI 분석", "케어 일정"], key=f"plant_tabs_{plant['id']}", on_change="rerun")
    with overview:
        left, right = st.columns([1.15, 1], gap="medium")
        with left, st.container(border=True, key="detail_recent"):
            st.subheader("최근 관리 기록")
            st.caption("작은 관찰부터 차곡차곡")
            ui.timeline(store, logs, CARE_TYPES, OUTCOMES, limit=3)
            if logs:
                st.button("관리 기록 더 보기", key="detail_more_records", width="stretch",
                          on_click=ui.open_tab, args=(plant['id'], '관리 기록'))
            else:
                st.button("첫 관찰 남기기", key="detail_first_record", width="stretch",
                          on_click=ui.start_record, args=(plant['id'],))
        with right:
            with st.container(border=True, key="detail_ai_summary"):
                st.subheader("AI와 함께 살펴보기")
                if analyses:
                    latest_result = analyses[0]['result']
                    partner_note(latest_result['summary'], analyses[0]['input'], latest_result['checks'][0] if latest_result['checks'] else None)
                    st.caption("저장된 관찰이에요. 현재 상태와 다를 수 있어요.")
                else:
                    st.html('<div class="detail-ai-empty"><b>아직 AI 관찰이 없어요</b>'
                            '<p>현재 모습과 쌓인 기록을 바탕으로<br>다음에 확인할 일을 함께 찾아요.</p></div>')
                st.button("분석 자세히 보기" if analyses else "AI 분석 열기", key="detail_more_ai", width="stretch",
                          on_click=ui.open_tab, args=(plant['id'], 'AI 분석'))
            followed = [s for s in store.list_suggestions(plant["id"]) if s["execution"]][:3]
            if followed:
                with st.container(key="detail_followups"):
                    st.subheader("관리 후 변화")
                    st.caption("실제로 관리한 뒤 관찰한 내용을 이어 남겨요.")
                    for suggestion in followed:
                        suggestion_card(store, suggestion, "overview")
    with care:
        render_records(store, plant, logs)
    with ai:
        render_analysis(store, plant, on_refresh=refresh_team_records)
    with schedules:
        render_schedules(store, plant)
    with st.container(key="detail_archive"), st.expander("이 식물의 기록 보관"):
        st.caption("관리 기록과 AI 분석을 JSON 파일로 보관해요. 사진까지 보관하려면 메뉴의 전체 정원 백업을 이용해 주세요.")
        download(store, "이 식물의 기록 내려받기", data=json.dumps(store.export_plant(plant["id"]), ensure_ascii=False, indent=2), file_name=f"plant-{plant['id']}-records.json", mime="application/json", help="사진까지 보관하려면 메뉴의 '기록 보관과 백업'에서 전체 정원 백업을 준비하세요.")
    with st.expander('이 식물 삭제'):
        st.caption('식물과 연결된 모든 기록, AI 분석, 일정과 사진을 함께 삭제해요.')
        if st.button('이 식물과 모든 데이터 삭제', key=f"delete_plant_open_{plant['id']}", type='secondary'):
            st.session_state[f"delete_plant_pending_{plant['id']}"] = True
    if st.session_state.get(f"delete_plant_pending_{plant['id']}"):
        confirm_plant_deletion(plant, logs, analyses, store.list_schedules(plant['id']))

default_view = st.session_state.get("_main_tab_target", "내 정원" if plants else "새 식물")
# Keep one tab widget across reruns instead of mounting a replacement below it.
garden_view, register_view, comparison_view = st.tabs(
    ["내 정원", "새 식물", "AI 비교"], default=default_view,
    key="main_views", on_change="rerun")
with garden_view:
    if selected_id == -1:
        garden()
    else:
        plant_detail(plant_by_id[selected_id])
with register_view:
    register_plant()
with comparison_view:
    comparison_screen(store, plants, on_refresh=refresh_team_records)
