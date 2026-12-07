"""AI 제안, 실제 실행, 이후 관찰을 연결하는 화면."""
from datetime import date, datetime
from hashlib import sha256
from html import escape
import sqlite3
from zoneinfo import ZoneInfo

import streamlit as st

from .constants import CARE_TYPES, OUTCOMES
from .media import PHOTO_UPLOAD_TYPES
from .time_utils import today_in_seoul

MODES = ["일반 기록", "AI 제안 실행", "실행 후 경과"]
RESULT_LABELS = {"unrecorded": "아직 모르겠어요", "improved": "좋아졌어요",
                 "unchanged": "비슷해요", "worse": "나빠졌어요"}


def open_care(plant_id, suggestion_id, mode):
    st.session_state[f"plant_tabs_{plant_id}"] = "관리 기록"
    st.session_state[f"care_mode_{plant_id}"] = mode
    st.session_state[f"care_suggestion_{plant_id}"] = suggestion_id
    st.session_state[f"care_compose_{plant_id}"] = True
    st.session_state[f"care_composer_generation_{plant_id}"] = st.session_state.get(f"care_composer_generation_{plant_id}", 0) + 1
    change_care_mode(plant_id)


def change_care_mode(plant_id):
    mode = st.session_state[f"care_mode_{plant_id}"]
    st.session_state["care_kind"] = None if mode == MODES[1] else ("observation" if mode == MODES[2] else "watering")
    st.session_state["care_notes"] = ""
    st.session_state.pop("care_date", None)
    st.session_state["care_outcome"] = "unrecorded"
    _reset_photo_upload(plant_id)


def _reset_photo_upload(plant_id):
    generation_key = f"care_photo_generation_{plant_id}"
    generation = st.session_state.get(generation_key, 0)
    st.session_state[f"care_photo_cleanup_{plant_id}"] = f"care_photo_{plant_id}_{generation}"
    st.session_state[generation_key] = generation + 1
    st.session_state.pop(f"care_photo_note_{plant_id}", None)


def _apply_photo_note(note):
    st.session_state["care_notes"] = note


def _care_photo_and_draft(plant, mode):
    """Offer one AI draft for a selected photo before the save form is submitted."""
    plant_id = plant["id"]
    if cleanup := st.session_state.pop(f"care_photo_cleanup_{plant_id}", None):
        st.session_state.pop(cleanup, None)
    generation = st.session_state.get(f"care_photo_generation_{plant_id}", 0)
    photo = st.file_uploader("오늘의 사진", type=PHOTO_UPLOAD_TYPES, max_upload_size=10,
                             key=f"care_photo_{plant_id}_{generation}")
    if photo is None or mode == MODES[1]:
        return photo

    st.caption("사진을 선택하면 AI가 보이는 상태만 짧게 제안해요. 문구를 확인한 뒤 메모에 적용할 수 있어요.")
    consent = st.checkbox("사진을 Google Gemini로 보내 관찰 문구 제안받기",
                          value=bool(plant["auto_ai_enabled"]), key=f"care_photo_note_consent_{plant_id}")
    if not consent:
        return photo
    st.caption("사진 선택 시 Gemini 요청 1회가 발생해요. 자동 관찰이 켜져 있다면 기록 저장 때 분석 요청이 한 번 더 발생해요.")

    digest = sha256(photo.getvalue()).hexdigest()
    cache_key = f"care_photo_note_{plant_id}"
    cached = st.session_state.get(cache_key)
    if cached and cached["digest"] != digest and st.session_state.get("care_notes") == cached.get("note"):
        st.session_state["care_notes"] = ""
    if not cached or cached["digest"] != digest:
        from .ai_ui import api_key
        from .gemini import AnalysisError, suggest_photo_note
        key = api_key()
        if not key:
            st.info("AI 문구 제안을 사용할 수 없어요. Gemini 연결 설정을 확인해 주세요. 사진과 기록은 직접 저장할 수 있어요.")
            return photo
        try:
            with st.spinner("사진을 보고 관찰 문구를 제안하고 있어요…"):
                note = suggest_photo_note(key, photo.getvalue())
            cached = {"digest": digest, "note": note, "error": None}
        except (AnalysisError, ValueError, OSError) as error:
            cached = {"digest": digest, "note": None, "error": str(error)}
        st.session_state[cache_key] = cached
    if cached["error"]:
        st.warning(cached["error"])
        if st.button("AI 문구 다시 제안받기", key=f"care_photo_note_retry_{plant_id}"):
            st.session_state.pop(cache_key, None)
            st.rerun()
    else:
        with st.container(border=True):
            st.write("**AI가 제안한 관찰 문구**")
            st.write(cached["note"])
            st.caption("사진만 보고 쓴 초안이에요. 실제로 한 관리와 다른 내용은 직접 고쳐 주세요.")
            st.button("이 문구를 메모에 적용", key=f"care_photo_note_apply_{plant_id}",
                      on_click=_apply_photo_note, args=(cached["note"],))
    return photo


def suggested_date(suggestion):
    return datetime.fromisoformat(suggestion["suggested_at"]).astimezone(ZoneInfo("Asia/Seoul")).date()


def suggestion_card(store, suggestion, prefix):
    """실제 기록에 근거한 상태와 다음 기록 버튼. AI를 호출하지 않는다."""
    with st.container(border=True):
        st.write(suggestion["suggestion_text"])
        execution = suggestion["execution"]
        if not execution:
            st.caption("실행 기록 없음 · 먼저 제안의 확인 조건을 살펴보세요.")
            label, mode = "관리 기록 남기기", MODES[1]
        else:
            st.caption(f"실행 기록 · {execution['occurred_on']} · {CARE_TYPES[execution['kind']]}")
            st.write(execution["notes"])
            observations = suggestion["observations"]
            if observations:
                latest = observations[-1]
                st.caption(f"최근 경과 · {latest['occurred_on']} · {RESULT_LABELS[latest['outcome']]}")
                with st.expander(f"이후 관찰 {len(observations)}건 보기"):
                    for log in observations:
                        st.write(f"**{log['occurred_on']} · {RESULT_LABELS[log['outcome']]}**")
                        if log["notes"]:
                            st.write(log["notes"])
                        if log["photo_path"]:
                            from .ui import display_photo
                            display_photo(store, log['photo_path'], width=260)
            else:
                st.caption("이후 경과 미확인 · 변화를 관찰한 뒤 남겨 주세요.")
            label, mode = "이후 상태 남기기", MODES[2]
        st.button(label, key=f"{prefix}_suggestion_{suggestion['id']}", width="stretch",
                  on_click=open_care, args=(suggestion["plant_id"], suggestion["id"], mode))
        if not execution:
            from .schedule_ui import prepare_ai_schedule
            from .ui import open_tab
            planned = any(item['status'] == 'pending' and item['source_suggestion_id'] == suggestion['id']
                          for item in store.list_schedules(suggestion['plant_id']))
            if planned:
                st.caption('이 제안으로 예정된 일정이 있어요. 실제로 관리하기 전까지 실행 기록은 생기지 않아요.')
                st.button('예정된 일정 보기', key=f"{prefix}_schedule_{suggestion['id']}", width='stretch',
                          on_click=open_tab, args=(suggestion['plant_id'], '케어 일정'))
            else:
                st.button('AI 제안으로 일정 만들기', key=f"{prefix}_schedule_{suggestion['id']}", width='stretch',
                          on_click=prepare_ai_schedule, args=(suggestion['plant_id'], suggestion['id']))


def show_delete_confirmation(plant_id, log_id):
    st.session_state[f'care_delete_pending_{plant_id}'] = log_id
    st.session_state.pop(f'care_delete_error_{plant_id}', None)


def delete_selected_log(store, plant_id, log_id):
    """Delete only the record currently confirmed in its own card."""
    if st.session_state.get(f'care_delete_pending_{plant_id}') != log_id:
        return
    try:
        store.delete_log(plant_id, log_id)
    except ValueError as error:
        st.session_state[f'care_delete_error_{plant_id}'] = str(error)
    except (OSError, sqlite3.Error):
        st.session_state[f'care_delete_error_{plant_id}'] = '기록을 삭제하지 못했어요. 새로고침해 저장 상태를 확인해 주세요.'
    else:
        st.session_state['_notice'] = '선택한 기록을 삭제했어요.'
        st.session_state.pop(f'care_delete_pending_{plant_id}', None)


def record_delete_button(plant_id, log):
    log_id = log['id']
    st.button('🗑️', key=f'care_delete_open_{plant_id}_{log_id}', help='이 기록 삭제',
              type='secondary', width='stretch',
              on_click=show_delete_confirmation, args=(plant_id, log_id))


@st.dialog('삭제하시겠습니까?', width='small', dismissible=False)
def confirm_record_deletion(store, plant_id, log):
    log_id = log['id']
    st.write(f"{log['occurred_on']} · {CARE_TYPES[log['kind']]} 기록을 삭제합니다.")
    st.caption('기록 사진과 이 기록에서 만든 자동 AI 분석도 함께 삭제돼요.')
    cancel, confirm = st.columns(2, gap='small')
    if cancel.button('취소', key=f'care_delete_cancel_{plant_id}_{log_id}', width='stretch'):
        st.session_state.pop(f'care_delete_pending_{plant_id}', None)
        st.session_state.pop(f'care_delete_error_{plant_id}', None)
        st.rerun()
    if confirm.button('삭제', key=f'care_delete_confirm_{plant_id}_{log_id}', type='primary', width='stretch'):
        delete_selected_log(store, plant_id, log_id)
        if f'care_delete_pending_{plant_id}' not in st.session_state:
            st.rerun()
    if error := st.session_state.pop(f'care_delete_error_{plant_id}', None):
        st.error(error)


def render_records(store, plant, logs):
    """기록 작성과 저장된 관찰을 구분한다. 화면 탐색은 외부 요청이나 저장을 하지 않는다."""
    from . import ui
    plant_id = plant['id']
    mode = st.session_state.get(f'care_mode_{plant_id}', MODES[0])
    photos = sum(bool(log['photo_path']) for log in logs)
    latest = escape(logs[0]['occurred_on']) if logs else '아직 없음'
    with st.container(key='care_workspace'):
        st.html('<section class="care-intro" aria-label="관리 기록 요약">'
                '<span class="care-label">나의 식물 일지</span><h3>작은 변화를 차곡차곡</h3>'
                '<p>실제로 한 관리와 관찰한 변화를 이 식물의 이야기로 남겨요.</p>'
                f'<div class="care-totals"><span>전체 기록 <b>{len(logs)}</b></span>'
                f'<span>사진 기록 <b>{photos}</b></span><span>최근 기록 <b>{latest}</b></span></div></section>')
        auto_ai_setting(store, plant)
        generation = st.session_state.get(f'care_composer_generation_{plant_id}', 0)
        expanded = not logs or mode != MODES[0] or st.session_state.get(f'care_compose_{plant_id}', False)
        with st.container(key=f'care_composer_{plant_id}_{generation}'), st.expander('＋ 새 관리 기록', expanded=expanded):
            care_form(store, plant_id)
        with st.container(key='care_history'):
            st.html('<div class="care-history-heading"><h3>쌓아둔 관리 기록</h3>'
                    f'<span>{len(logs)}건</span></div>')
            st.caption('기록한 날짜를 기준으로 최근 기록부터 보여드려요.')
            filtered = logs
            if logs:
                selected = st.selectbox('기록 종류', [None, *CARE_TYPES],
                                        format_func=lambda kind: '전체 기록' if kind is None else CARE_TYPES[kind],
                                        key=f'care_history_kind_{plant_id}')
                filtered = [log for log in logs if selected is None or log['kind'] == selected]
                if not filtered:
                    st.html('<div class="care-empty"><b>이 종류의 기록은 아직 없어요</b>'
                            '<p>전체 기록을 선택하면 다른 관리와 관찰을 볼 수 있어요.</p></div>')
            if filtered or not logs:
                ui.timeline(store, filtered, CARE_TYPES, OUTCOMES, journal=True,
                            card_header=lambda log: record_delete_button(plant_id, log))
            pending = st.session_state.get(f'care_delete_pending_{plant_id}')
            selected_log = next((log for log in logs if log['id'] == pending), None)
            if selected_log:
                confirm_record_deletion(store, plant_id, selected_log)


def auto_ai_setting(store, plant):
    """Keep the per-plant choice visible before a new record is written."""
    from .ai_ui import api_key
    plant_id = plant['id']
    enabled = bool(plant['auto_ai_enabled'])
    with st.container(border=True, key=f'care_auto_ai_{plant_id}'):
        st.html('<div class="care-auto-ai-label">AI와 함께 관찰하기</div>'
                f'<div class="care-auto-ai-title">{"새 기록을 저장하면 AI가 자동으로 살펴봐요" if enabled else "새 기록마다 AI 관찰을 이어갈까요?"}</div>')
        st.caption('켜두면 기록을 저장할 때마다 최근 관리 기록과 이전 제안·경과를 함께 살펴보고 결과를 이 식물에 저장해요. '
                   '새 사진이 없으면 대표 사진이나 지난 사진은 종류를 알아보는 참고로만 사용해요.')
        st.caption('식물 정보·기록과 새 사진이 있으면 같은 식물의 이전 사진 최대 3장(총 최대 4장)을 Google Gemini로 보냅니다. '
                   '사진이 없으면 대표 사진 또는 지난 사진 한 장만 참고합니다. 날씨는 자동으로 보내지 않아요. '
                   'API 사용량이 발생하며 결제 설정에 따라 과금될 수 있어요.')
        available = bool(api_key())
        if not available and not enabled:
            st.info('AI 분석 연결이 준비되면 자동 관찰을 켤 수 있어요.')
        if st.button('자동 관찰 끄기' if enabled else 'Google Gemini 자동 관찰 켜기',
                     key=f'auto_ai_change_{plant_id}', disabled=not enabled and not available):
            try:
                store.set_auto_ai(plant_id, not enabled)
            except (ValueError, OSError, sqlite3.Error):
                st.error('설정을 저장하지 못했어요. 저장소 상태를 확인해 주세요.')
            else:
                st.session_state['_notice'] = '자동 AI 관찰을 껐어요.' if enabled else '이 식물의 자동 AI 관찰을 켰어요.'
                st.session_state[f'care_photo_note_consent_{plant_id}'] = not enabled
                st.rerun()


def care_form(store, plant_id):
    plant = store.get_plant(plant_id)
    mode = st.radio("남길 기록", MODES, horizontal=True, key=f"care_mode_{plant_id}",
                    on_change=change_care_mode, args=(plant_id,))
    suggestions = store.list_suggestions(plant_id)
    eligible = [s for s in suggestions if (not s["execution"] if mode == MODES[1] else bool(s["execution"]))]
    suggestion = None
    if mode != MODES[0]:
        if not eligible:
            st.info("연결할 AI 제안이 없어요. AI 분석 탭에서 분석을 먼저 남겨 주세요." if mode == MODES[1]
                    else "AI 제안에 연결한 실행 기록을 먼저 남겨 주세요.")
            st.caption('제안과 연결하지 않고 남기려면 일반 기록을 선택해 주세요.')
            return
        choices = {s["id"]: s for s in eligible}
        selection_key = f"care_suggestion_{plant_id}"
        if st.session_state.get(selection_key) not in [None, *choices]:
            st.session_state[selection_key] = None
        selected = st.selectbox("연결할 AI 제안", [None, *choices], key=selection_key,
                                format_func=lambda sid: "제안을 선택해 주세요" if sid is None else
                                f"{suggested_date(choices[sid])} · {choices[sid]['suggestion_text'][:60]}")
        if selected is None:
            return
        suggestion = choices[selected]
        st.html('<div class="care-link-note"><b>연결할 AI 제안</b>'
                f'<p>{escape(suggestion["suggestion_text"])}</p></div>')
        analyses = {item['id']: item for item in store.list_analyses(plant_id)}
        analysis = analyses.get(suggestion['analysis_id'])
        if analysis:
            with st.expander('제안의 확인 조건과 분석 한계'):
                for check in analysis['result']['checks']:
                    st.write('• ' + check)
                st.caption(analysis['result']['uncertainty'])

    titles = {MODES[0]: "오늘의 관리 기록", MODES[1]: "제안에 따라 관리했어요", MODES[2]: "관리 후, 어떻게 달라졌나요?"}
    st.subheader(titles[mode])
    if mode == MODES[1]:
        st.caption("실제로 한 관리를 적어 주세요. 물을 주지 않고 지켜봤다면 '상태 관찰'을 선택하세요.")
    elif mode == MODES[2]:
        st.caption("관찰한 변화만 남겨 주세요. 상태 변화만으로 관리의 효과를 확정하지 않습니다.")
    else:
        st.caption("무엇을 했는지, 이후 상태는 어떤지 차근차근 남겨주세요.")
    earliest = None
    if suggestion:
        earliest = (date.fromisoformat(suggestion["execution"]["occurred_on"]) if mode == MODES[2] else
                    suggested_date(suggestion))
    photo = _care_photo_and_draft(plant, mode)
    with st.form(f"care_log_{plant_id}", clear_on_submit=True):
        left, right = st.columns(2)
        with left:
            options = ["observation"] if mode == MODES[2] else list(CARE_TYPES)
            kind = st.selectbox("관리 종류", options, format_func=CARE_TYPES.get, key="care_kind",
                                index=None if mode == MODES[1] else 0, disabled=mode == MODES[2],
                                placeholder="실제로 한 관리를 선택하세요")
        with right:
            today = today_in_seoul()
            if st.session_state.get("care_date") is None:
                st.session_state.pop("care_date", None)
            occurred_on = st.date_input("기록 날짜", value=today, min_value=earliest, max_value=today, key="care_date")
        outcome = "unrecorded"
        if mode != MODES[1]:
            outcome = st.selectbox("관리 후 관찰한 상태" if mode == MODES[2] else "이전 기록과 비교한 상태",
                                   list(OUTCOMES), format_func=(RESULT_LABELS.get if mode == MODES[2] else OUTCOMES.get),
                                   help="경과를 아직 확인하지 않았다면 미확인으로 남겨 주세요.", key="care_outcome")
        notes = st.text_area("실제로 한 관리 *" if mode == MODES[1] else "상태와 메모", max_chars=3000,
                             placeholder="확인한 흙 상태, 실제로 한 관리나 이후 잎의 변화를 적어주세요.", key="care_notes")
        label = "기록 저장" if mode == MODES[0] else ("실행 기록 저장" if mode == MODES[1] else "경과 기록 저장")
        save = st.form_submit_button(label, type="primary", width="stretch")
    if save:
        try:
            log_id = store.add_log(plant_id=plant_id, kind=kind, occurred_on=occurred_on, notes=notes, outcome=outcome,
                                   photo=photo.getvalue() if photo is not None else None,
                                   suggestion_id=suggestion["id"] if suggestion else None,
                                   link_type=("execution" if mode == MODES[1] else "outcome") if suggestion else None)
        except ValueError as error:
            st.error(str(error))
        except OSError as error:
            from .cloud_store import CloudError
            st.error(str(error) if isinstance(error, CloudError) else '기록을 저장하지 못했어요. 저장소 상태를 확인해 주세요.')
        except sqlite3.Error:
            st.error("기록을 저장하지 못했어요. 저장 폴더와 디스크 공간을 확인해 주세요.")
        else:
            st.session_state["_notice"] = "관리 기록을 저장했어요." if not suggestion else "AI 제안과 연결해 기록을 저장했어요."
            _reset_photo_upload(plant_id)
            st.session_state.pop(f'care_compose_{plant_id}', None)
            if mode == MODES[1]:
                st.session_state[f"care_after_save_{plant_id}"] = (suggestion["id"], MODES[2])
            if plant['auto_ai_enabled']:
                from .ai_ui import analyze_saved_log
                from .gemini import AnalysisError
                try:
                    with st.spinner('기록을 저장했어요. AI가 새 모습을 함께 살펴보고 있어요…'):
                        analyzed = analyze_saved_log(store, plant_id, log_id)
                except (AnalysisError, ValueError, OSError, sqlite3.Error):
                    st.session_state['_warning'] = '관리 기록은 저장됐어요. AI 관찰은 완료되지 않았어요. AI 분석 화면에서 이 기록의 관찰을 다시 시도할 수 있어요.'
                else:
                    if analyzed:
                        st.session_state['_notice'] = '관리 기록과 AI 관찰을 저장했어요. AI가 살펴본 내용과 다음 할 일을 확인해 보세요.'
                        st.session_state['_open_ai_after_save'] = plant_id
            st.rerun()
