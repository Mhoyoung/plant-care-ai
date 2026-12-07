"""분석 요청과 저장된 결과 화면."""

import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import streamlit as st

from .gemini import AnalysisError, MODEL, analysis_context, analyze
from .media import PHOTO_UPLOAD_TYPES
from .ui import display_photo
from .weather import REGIONS, WeatherError, fetch_weather, unavailable_weather
from .weather_ui import region_settings, show_weather
from .insight_ui import render_insight


def api_key() -> str:
    if value := os.environ.get("GEMINI_API_KEY", "").strip():
        return value
    try:
        return str(st.secrets.get("GEMINI_API_KEY", "")).strip()
    except (FileNotFoundError, st.errors.StreamlitSecretNotFoundError):
        return ""


def analyze_saved_log(store, plant_id: int, log_id: int, *, repeat: bool = False) -> bool:
    """Analyze a saved record, keeping earlier results when explicitly repeated."""
    plant = store.get_plant(plant_id)
    if not repeat and not plant['auto_ai_enabled']:
        return False
    logs = store.list_logs(plant_id)
    log = next((item for item in logs if item['id'] == log_id), None)
    if log is None:
        return False
    analyses = store.list_analyses(plant_id)
    if not repeat and any(item['source_log_id'] == log_id for item in analyses):
        return False
    photo_path = log['photo_path']
    photo_source = f"이번 관리 기록 사진 · 기록 날짜 {log['occurred_on']}" if photo_path else None
    if not photo_path and plant['photo_path']:
        photo_path = plant['photo_path']
        photo_source = '식물 등록 때 저장한 대표 사진 · 현재 모습은 아닐 수 있음'
    if not photo_path:
        previous = next((item for item in logs if item['id'] != log_id and item['photo_path']), None)
        if previous:
            photo_path = previous['photo_path']
            photo_source = f"지난 관리 기록 사진 · 기록 날짜 {previous['occurred_on']} · 현재 모습이 아님"
    image = store.read_photo(photo_path) if photo_path else None
    from .constants import CARE_TYPES, OUTCOMES
    previous_photos = []
    if log['photo_path']:
        candidates = [item for item in logs if item['id'] != log_id and item['id'] < log_id
                      and item['occurred_on'] <= log['occurred_on'] and item['photo_path']]
        for previous in reversed(candidates[:3]):
            label = (f"기록 날짜 {previous['occurred_on']} · {CARE_TYPES[previous['kind']]} · "
                     f"당시 메모: {(previous['notes'] or '없음')[:160]} · 과거 상태")
            previous_photos.append((label, store.read_photo(previous['photo_path'])))
    state = f"{CARE_TYPES[log['kind']]} 기록: {log['notes'] or '추가 메모 없음'}"
    if log['outcome'] != 'unrecorded':
        state += f" · 관찰한 변화: {OUTCOMES[log['outcome']]}"
    context = analysis_context(store, plant_id, state, image is not None, photo_source=photo_source,
                               current_record=log)
    if previous_photos:
        context['photo_comparison'] = {
            'previous_records': [label for label, _ in previous_photos],
            'current_record': photo_source,
            'record_dates_are_not_verified_capture_dates': True,
        }
    if repeat:
        baseline = next((item for item in reversed(analyses) if item['source_log_id'] == log_id), None)
        if baseline is None or baseline['input'].get('photo_comparison') != context.get('photo_comparison'):
            raise AnalysisError('처음 분석할 때의 사진 구성을 확인할 수 없어 재분석하지 않았어요.')
        # Keep the original question, records and dates identical for a fair prompt comparison.
        context = baseline['input']
    result, usage = analyze(api_key(), context, image, previous_photos=previous_photos)
    store.add_analysis(plant_id, MODEL, context, result, usage, image, source_log_id=log_id)
    return True


def render_analysis(store, plant, on_refresh=None):
    analyses = store.list_analyses(plant["id"])
    automatic = bool(plant['auto_ai_enabled'])
    with st.container(key="analysis_workspace"):
        st.html('<section class="analysis-intro" aria-label="AI 분석 안내">'
                '<span class="analysis-label">AI 식물 파트너</span>'
                '<h3>오늘의 변화를 함께 살펴봐요</h3>'
                '<p>관리 기록이 쌓일수록 이전 모습과 오늘의 변화를 함께 참고해요.</p>'
                '<ol class="analysis-steps" aria-label="분석 순서">'
                '<li><span>1</span>기록 남기기</li><li><span>2</span>AI 관찰</li>'
                '<li><span>3</span>다음 변화 확인</li></ol></section>')
        if automatic:
            st.success('자동 관찰이 켜져 있어요. 새 사진 기록을 저장하면 이전 사진 최대 3장과 함께 AI가 살펴봐요. 사진 없는 기록도 분석해요.')
        else:
            st.info('이 식물의 자동 관찰은 꺼져 있어요. 관리 기록 화면에서 켜면 다음 기록부터 자동으로 분석해요.')
            from .ui import open_tab
            st.button('관리 기록에서 자동 관찰 설정하기', key=f'ai_open_auto_{plant["id"]}',
                      on_click=open_tab, args=(plant['id'], '관리 기록'))
        if automatic:
            _retry_latest_unobserved_log(store, plant, analyses, on_refresh)
        with st.container(key="analysis_draft"), st.expander("추가로 AI에게 질문하기", expanded=False):
            st.caption('관리 기록과 별개로 지금 궁금한 점을 직접 물어볼 수 있어요.')
            _analysis_request(store, plant, on_refresh)
        _analysis_history(store, plant, on_refresh)


def _retry_latest_unobserved_log(store, plant, analyses, on_refresh):
    logs = store.list_logs(plant['id'])
    if not logs or any(item['source_log_id'] == logs[0]['id'] for item in analyses):
        return
    latest = logs[0]
    st.info(f"{latest['occurred_on']} 관리 기록에 연결된 AI 관찰이 아직 없어요.")
    st.caption('이 기록의 사진과 이전 사진 최대 3장, 식물 기록을 Google Gemini로 보내 관찰을 다시 요청할 수 있어요. 요청은 한 번만 실행해요.')
    consent = st.checkbox('저장된 사진과 식물 기록을 Google Gemini로 보내는 데 동의해요.',
                          key=f"retry_log_consent_{latest['id']}")
    if st.button('이 기록 AI 관찰 다시 시도', key=f"retry_log_analysis_{latest['id']}",
                 disabled=not bool(api_key())):
        if not consent:
            st.error('사진과 기록 전송에 동의해 주세요.')
            return
        try:
            with st.spinner('저장된 기록을 AI가 다시 살펴보고 있어요…'):
                analyzed = analyze_saved_log(store, plant['id'], latest['id'])
        except (AnalysisError, ValueError) as error:
            st.error(str(error))
        except (OSError, sqlite3.Error):
            st.error('사진을 읽거나 AI 관찰을 저장하지 못했어요. 잠시 후 다시 시도해 주세요.')
        else:
            if analyzed:
                if on_refresh:
                    on_refresh()
                st.session_state['_notice'] = '이 관리 기록에 연결된 AI 관찰을 저장했어요.'
                st.rerun()
            else:
                st.info('이 기록의 AI 관찰이 이미 저장됐어요. 목록을 새로고침해 확인해 주세요.')


def _analysis_request(store, plant, on_refresh):
    region = region_settings(store, plant['id'])
    key = api_key()
    if not key:
        st.info("AI 분석 연결을 준비 중이에요. 관리자에게 연결 설정을 확인해 달라고 요청해 주세요.")
    with st.form(f"analysis_{plant['id']}"):
        st.html('<div class="analysis-form-heading">현재 상태와 사진</div>'
                '<p class="analysis-form-hint">잎·흙·최근 변화 중 직접 확인한 내용을 알려주세요. 사진은 선택이에요.</p>')
        left, right = st.columns([1.2, 1], gap="medium")
        with left:
            state = st.text_area("지금 상태와 궁금한 점", max_chars=3000, height=145,
                             placeholder="예: 잎이 처져 있어요. 물을 더 줘야 할까요?", key="ai_state")
        with right:
            photo = st.file_uploader("분석할 현재 사진 (선택)", type=PHOTO_UPLOAD_TYPES, max_upload_size=10, key="ai_photo")
            use_registered = st.checkbox("새 사진이 없으면 등록 사진 함께 보내기", value=False, key="ai_use_registered",
                                       disabled=not bool(plant["photo_path"]))
        include_weather = st.checkbox('선택한 지역의 실외 날씨 함께 참고', value=False,
                                      key=f'ai_weather_{plant["id"]}', disabled=region is None)
        if region:
            st.caption(f'{REGIONS[region][0]}의 대표 좌표로 Open-Meteo에 날씨를 요청하고, 받은 날씨를 Gemini 분석에 포함합니다.')
        else:
            st.caption('날씨도 참고하려면 위의 지역 설정을 펼쳐 도시를 저장해 주세요.')
        st.html('<div class="analysis-confirm-heading">전송 전에 확인해 주세요</div>')
        st.caption('입력한 상태·관리 기록·이전 제안과 경과를 Google Gemini로 보냅니다. 사진을 선택하면 식물 종류도 추정해요. 날씨는 선택한 경우에만 포함해요.')
        with st.expander("분석에 사용하는 정보와 무료 구간 안내"):
            st.caption("현재 상태와 최근 관리 기록 최대 30건, 이전 제안 최대 10건과 각 제안의 최근 경과 3건, 선택한 사진 1장을 Google Gemini로 보냅니다. "
                       "선택한 경우 지역 실외 날씨도 함께 보냅니다. 무료 구간 데이터는 Google 제품 개선에 사용될 수 있어요.")
            st.caption("무료 사용은 AI Studio의 Free Tier 프로젝트에서 설정해 주세요. "
                       "앱은 결제 상태를 확인할 수 없으며, 결제를 연결한 프로젝트의 키는 과금될 수 있어요.")
            st.caption(f"사용 모델: {MODEL} · 직접 요청하거나 자동 관찰을 켠 식물의 새 관리 기록을 저장할 때 호출")
            st.markdown('[프로젝트·모델의 실제 요청 한도 확인](https://aistudio.google.com/rate-limit) · [429 원인별 안내](https://ai.google.dev/gemini-api/docs/api-errors?hl=ko)')
        consent = st.checkbox("사진·식물 기록과 선택한 날씨를 Google로 보내 분석하는 데 동의해요.", key="ai_consent")
        submit = st.form_submit_button("Gemini로 분석", type="primary", disabled=not bool(key), width="stretch", on_click=on_refresh)
    if submit:
        if not consent:
            st.error("사진과 기록 전송 안내를 확인하고 체크해 주세요.")
        elif not state.strip():
            st.error("지금 상태나 궁금한 점을 입력해 주세요.")
        else:
            try:
                image = photo.getvalue() if photo is not None else (
                    store.read_photo(plant["photo_path"]) if use_registered and plant["photo_path"] else None
                )
                weather = None
                if include_weather and region:
                    try:
                        with st.spinner('분석에 참고할 실외 날씨를 확인하고 있어요…'):
                            weather = fetch_weather(region)
                    except WeatherError as error:
                        st.warning(f'{error} 이번에는 사진과 기록으로만 분석합니다.')
                        weather = unavailable_weather(region)
                photo_source = ('이번 분석에 새로 올린 사진' if photo is not None else
                                '식물 등록 때 저장한 대표 사진 · 현재 모습은 아닐 수 있음' if image is not None else None)
                context = analysis_context(store, plant["id"], state, image is not None, weather,
                                           photo_source=photo_source)
                with st.spinner("사진과 관리 기록을 분석하고 있어요…"):
                    result, usage = analyze(key, context, image)
                try:
                    store.add_analysis(plant["id"], MODEL, context, result, usage, image)
                except (ValueError, OSError, sqlite3.Error):
                    st.error("분석은 완료됐지만 저장하지 못했어요. 아래 결과를 복사해 두세요.")
                    st.json(result)
                else:
                    st.success("분석 결과를 저장했어요.")
            except (AnalysisError, ValueError) as error:
                st.error(str(error))
            except OSError:
                st.error("분석할 사진을 읽지 못했어요. 사진 파일을 확인해 주세요.")



def _analysis_history(store, plant, on_refresh):
    analyses = store.list_analyses(plant["id"])
    suggestions = store.list_suggestions(plant["id"])
    logs_by_id = {log['id']: log for log in store.list_logs(plant['id'])}
    with st.container(key="analysis_history"):
        st.html('<div class="analysis-history-heading"><h3>쌓아둔 AI 관찰</h3>'
                f'<span>{len(analyses)}건</span></div>')
        st.caption("저장 당시의 관찰이에요. AI 제안과 실제로 한 관리 기록은 구분해서 보관해요.")
        if not analyses:
            st.html('<div class="analysis-empty"><b>아직 저장된 AI 관찰이 없어요</b>'
                    '<p>자동 관찰을 켜고 기록을 남기거나 직접 분석을 요청하면<br>이 식물의 관찰을 여기에서 이어볼 수 있어요.</p></div>')
        for index, analysis in enumerate(analyses):
            _saved_analysis(store, analysis, index, suggestions, logs_by_id,
                            plant['id'], on_refresh)


def _saved_analysis(store, analysis, index, suggestions, logs_by_id, plant_id, on_refresh):
    timestamp = datetime.fromisoformat(analysis["created_at"]).astimezone(ZoneInfo("Asia/Seoul"))
    origin = '자동 관찰' if analysis['source_log_id'] else '직접 요청'
    with st.expander(f"{timestamp:%Y.%m.%d %H:%M} · {origin}", expanded=index == 0):
        result = analysis["result"]
        if source := logs_by_id.get(analysis['source_log_id']):
            st.caption(f"{source['occurred_on']} 관리 기록을 저장한 뒤 남긴 AI 관찰이에요.")
        if index == 0 and source and source['photo_path'] and analysis['input'].get('photo_comparison'):
            with st.expander('같은 사진으로 다시 비교하기'):
                st.caption('처음 분석할 때의 사진·질문·기록 정보를 그대로 다시 Gemini에 보내요. 관리 기록과 기존 AI 결과는 그대로 두고 새 결과를 추가합니다. 요청은 한 번만 실행해요.')
                consent = st.checkbox('저장된 사진과 식물 기록을 Google Gemini로 다시 보내는 데 동의해요.',
                                      key=f"repeat_consent_{analysis['id']}")
                if st.button('같은 사진 재분석', key=f"repeat_analysis_{analysis['id']}",
                             disabled=not bool(api_key())):
                    if not consent:
                        st.error('사진과 기록 전송에 동의해 주세요.')
                    else:
                        try:
                            with st.spinner('같은 사진을 다시 비교하고 있어요…'):
                                analyze_saved_log(store, plant_id, source['id'], repeat=True)
                        except (AnalysisError, ValueError) as error:
                            st.error(str(error))
                        except (OSError, sqlite3.Error):
                            st.error('사진을 읽거나 재분석 결과를 저장하지 못했어요. 잠시 후 다시 시도해 주세요.')
                        else:
                            if on_refresh:
                                on_refresh()
                            st.session_state['_notice'] = '같은 사진의 새 AI 관찰을 저장했어요. 이전 결과와 비교해 보세요.'
                            st.rerun()
        render_insight(result, analysis['input'], f"analysis_{analysis['id']}", store=store,
                       suggestions=[s for s in suggestions if s['analysis_id'] == analysis['id']])
        if weather := analysis['input'].get('outdoor_weather'):
            with st.expander('분석 당시 참고한 지역 날씨'):
                show_weather(weather)
        with st.expander("AI가 참고한 사진·기록"):
            st.caption('이 결과를 만들 때 보낸 자료예요. AI의 관찰이 사진과 기록에 맞는지 확인할 수 있어요.')
            if comparison := analysis['input'].get('photo_comparison'):
                st.markdown('**과거 사진 순서**')
                for number, label in enumerate(comparison['previous_records'], 1):
                    st.write(f'{number}. {label}')
                st.caption('과거 사진의 원본은 해당 관리 기록에서 볼 수 있어요.')
            if analysis["photo_path"]:
                st.caption('이번에 보낸 사진 · ' + analysis['input'].get('photo_source', '사진 출처 미기록'))
                display_photo(store, analysis['photo_path'], width=320)
            st.markdown('**당시 남긴 상태·질문**')
            st.write(analysis['input']['current_state'])
            previous = analysis["input"].get("previous_suggestions", [])
            st.caption(f"함께 참고한 관리 기록 {len(analysis['input'].get('recent_care_logs', []))}건"
                       f" · 이전 AI 제안 {len(previous)}건")
            with st.popover('분석 세부 정보'):
                if previous:
                    st.caption('이전 AI 제안과 기록된 실행·경과')
                    st.json(previous)
                st.caption(f"모델 {analysis['model']} · 응답에 포함된 전체 토큰 "
                           f"{analysis['usage'].get('total_tokens', '정보 없음')}")
