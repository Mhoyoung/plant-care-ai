import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from plant_care.storage import PlantStore
from plant_care.gemini import AnalysisError
from test_gemini import RESULT
from test_storage import test_photo_bytes


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def click_button(app, label):
    next(button for button in app.button if button.label == label).click().run()


class AppTests(unittest.TestCase):
    def test_care_history_requires_confirmation_before_deleting_one_record(self):
        from plant_care.time_utils import today_in_seoul
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                'PLANT_CARE_DATA_DIR': folder, 'STORAGE_BACKEND': 'local'}):
            store = PlantStore(folder)
            plant = store.add_plant('삭제 시험')
            wrong = store.add_log(plant, 'observation', today_in_seoul(), '잘못 올린 사진', photo=test_photo_bytes())
            keep = store.add_log(plant, 'watering', today_in_seoul(), '남길 기록')
            app = AppTest.from_file(str(APP_PATH)).run(timeout=20)
            app.button(key=f'open_plant_{plant}').click().run()
            app.button(key=f'care_delete_open_{plant}_{wrong}').click().run()
            self.assertEqual(len(store.list_logs(plant)), 2)
            self.assertEqual(app.session_state[f'care_delete_pending_{plant}'], wrong)
            app.button(key=f'care_delete_cancel_{plant}_{wrong}').click().run()
            self.assertEqual(len(store.list_logs(plant)), 2)
            app.button(key=f'care_delete_open_{plant}_{wrong}').click().run()
            app.button(key=f'care_delete_confirm_{plant}_{wrong}').click().run()
            self.assertEqual([log['id'] for log in store.list_logs(plant)], [keep])
            self.assertNotIn(f'care_delete_pending_{plant}', app.session_state)
            self.assertEqual(len(app.exception), 0)

    def test_care_history_filters_without_writes_and_keeps_full_notes_and_links(self):
        from plant_care.gemini import analysis_context
        from plant_care.time_utils import today_in_seoul
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as ai, patch("plant_care.ai_ui.fetch_weather") as weather:
            store = PlantStore(folder)
            plant = store.add_plant('일지 시험')
            store.add_analysis(plant, 'fixture', analysis_context(store, plant, '가상 질문', False), RESULT, {})
            sid = store.list_suggestions(plant)[0]['id']
            notes = '<b>원문</b>\n' + '긴 관찰 기록 ' * 180
            store.add_log(plant, 'watering', today_in_seoul(), '일반 물주기')
            store.add_log(plant, 'observation', today_in_seoul(), notes, photo=test_photo_bytes(), suggestion_id=sid, link_type='execution')
            original = store.list_logs(plant)
            app = AppTest.from_file(str(APP_PATH)).run(timeout=20)
            app.button(key=f'open_plant_{plant}').click().run()
            app.selectbox(key=f'care_history_kind_{plant}').select('observation').run()
            self.assertEqual(len(app.exception), 0)
            journal = app.get('html')
            self.assertTrue(any(('&lt;b&gt;원문&lt;/b&gt;\n' + '긴 관찰 기록 ' * 180).rstrip() in item.proto.body for item in journal))
            self.assertTrue(any(item.label == '연결된 AI 제안 보기' for item in app.expander))
            self.assertTrue(any(item.label == '전체 메모 보기' for item in app.expander))
            app.selectbox(key=f'care_history_kind_{plant}').select('repotting').run()
            self.assertTrue(any('이 종류의 기록은 아직 없어요' in item.proto.body for item in app.get('html')))
            app.button(key='detail_record').click().run()
            creator = next(item for item in app.expander if item.label == '＋ 새 관리 기록')
            self.assertTrue(creator.proto.expanded)
            self.assertEqual(app.selectbox(key='care_kind').value, 'observation')
            app.radio(key=f'care_mode_{plant}').set_value('실행 후 경과').run()
            app.selectbox(key=f'care_suggestion_{plant}').select(sid).run()
            self.assertEqual(app.date_input(key='care_date').value, today_in_seoul())
            self.assertEqual(store.list_logs(plant), original)
            ai.assert_not_called()
            weather.assert_not_called()

    def test_first_care_record_is_ready_without_creating_a_record(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as ai:
            store = PlantStore(folder)
            plant = store.add_plant('첫 일지')
            app = AppTest.from_file(str(APP_PATH)).run(timeout=20)
            app.button(key=f'open_plant_{plant}').click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertTrue(next(item for item in app.expander if item.label == '＋ 새 관리 기록').proto.expanded)
            self.assertTrue(any('아직 첫 페이지가 비어 있어요.' in item.proto.body for item in app.get('html')))
            self.assertEqual(store.list_logs(plant), [])
            ai.assert_not_called()

    def test_saved_ai_view_keeps_history_without_external_requests(self):
        from plant_care.gemini import analysis_context
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as ai, patch("plant_care.ai_ui.fetch_weather") as weather:
            store = PlantStore(folder)
            plant = store.add_plant("AI 화면 시험")
            store.add_analysis(plant, "fixture", analysis_context(store, plant, "지난 질문", False), RESULT, {})
            original = store.list_analyses(plant)
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key=f"open_plant_{plant}").click().run()
            app.button(key="detail_ai").click().run()
            self.assertTrue(any("직접 요청" in e.label for e in app.expander))
            app.button(key="detail_record").click().run()
            app.button(key="detail_ai").click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(store.list_analyses(plant), original)
            self.assertFalse(app.checkbox(key="ai_consent").value)
            ai.assert_not_called()
            weather.assert_not_called()

    def test_blank_ai_state_with_consent_does_not_send_weather_or_analysis(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.api_key", return_value="fixture-not-real"), \
                patch("plant_care.ai_ui.analyze") as ai, patch("plant_care.ai_ui.fetch_weather") as weather:
            store = PlantStore(folder)
            plant = store.add_plant("첫 분석 시험")
            store.set_weather_region(plant, "seoul")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key=f"open_plant_{plant}").click().run()
            app.checkbox(key=f"ai_weather_{plant}").check()
            app.checkbox(key="ai_consent").check()
            click_button(app, "Gemini로 분석")
            self.assertEqual(len(app.exception), 0)
            self.assertTrue(any("지금 상태나 궁금한 점" in e.value for e in app.error))
            self.assertEqual(store.list_analyses(plant), [])
            ai.assert_not_called()
            weather.assert_not_called()

    def test_detail_overview_shortcuts_keep_records_and_do_not_request_ai(self):
        from plant_care.time_utils import today_in_seoul
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as api:
            store = PlantStore(folder)
            plant = store.add_plant("상세 확인", notes="<b>원문 메모</b>\n" + "긴 메모 " * 200)
            saved_notes = store.get_plant(plant)["notes"]
            store.add_log(plant, "observation", today_in_seoul(), "가상 기록")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key=f"open_plant_{plant}").click().run()
            self.assertTrue(any(e.label == "식물 메모" for e in app.expander))
            app.button(key="detail_more_records").click().run()
            self.assertEqual(app.session_state[f"plant_tabs_{plant}"], "관리 기록")
            app.button(key="detail_more_ai").click().run()
            self.assertEqual(app.session_state[f"plant_tabs_{plant}"], "AI 분석")
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(store.list_logs(plant)), 1)
            self.assertEqual(store.list_analyses(plant), [])
            self.assertEqual(store.get_plant(plant)["notes"], saved_notes)
            api.assert_not_called()

    def test_empty_detail_first_observation_is_an_unsaved_draft(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as api:
            store = PlantStore(folder)
            plant = store.add_plant("처음 만난 식물")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key=f"open_plant_{plant}").click().run()
            app.button(key="detail_first_record").click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(app.session_state[f"plant_tabs_{plant}"], "관리 기록")
            self.assertEqual(app.selectbox(key="care_kind").value, "observation")
            self.assertEqual(store.list_logs(plant), [])
            self.assertIsNone(store.last_watered(plant))
            api.assert_not_called()

    def test_home_ai_shortcut_only_opens_analysis_without_request_or_write(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as api:
            store = PlantStore(folder)
            plant = store.add_plant("홈 시험 식물")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key="home_ai").click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(app.session_state['selected_plant'], plant)
            self.assertEqual(app.session_state[f'plant_tabs_{plant}'], 'AI 분석')
            self.assertEqual(store.list_analyses(plant), [])
            self.assertEqual(store.list_logs(plant), [])
            api.assert_not_called()

    def test_home_schedule_shortcut_opens_correct_plant_without_completing(self):
        from plant_care.time_utils import today_in_seoul
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}):
            store = PlantStore(folder)
            plant = store.add_plant("일정이 있는 식물")
            store.add_plant("다른 식물")
            sid = store.add_schedule(plant, "흙 상태 확인", "observation", today_in_seoul())
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key=f"due_open_{sid}").click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(app.session_state['selected_plant'], plant)
            self.assertEqual(app.session_state[f'plant_tabs_{plant}'], '케어 일정')
            self.assertEqual(store.list_schedules(plant)[0]['status'], 'pending')
            self.assertEqual(store.list_logs(plant), [])

    def test_comparison_question_survives_garden_actions_without_ai_calls_or_saves(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as api, patch("plant_care.comparison.analyze") as comparison_api:
            store = PlantStore(folder)
            plant = store.add_plant("이미 등록한 식물")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.radio(key="comparison_mode").set_value("내 식물 기록").run()
            app.text_area(key="comparison_question").set_value("작성 중인 비교 질문")
            app.button(key=f"open_plant_{plant}").click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(app.text_area(key="comparison_question").value, "작성 중인 비교 질문")
            self.assertEqual(len(store.list_plants()), 1)
            self.assertEqual(store.list_logs(plant), [])
            api.assert_not_called()
            comparison_api.assert_not_called()

    def test_registration_opens_new_plant_and_preserves_prepared_comparison(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as api, patch("plant_care.comparison.analyze") as comparison_api:
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key="comparison_prepare").click().run()
            trial_id = app.session_state['comparison_trial']['id']
            app.text_input(key="plant_name").set_value("새로 등록한 식물")
            click_button(app, "식물 등록")
            self.assertEqual(len(app.exception), 0)
            plant = PlantStore(folder).list_plants()[0]
            self.assertEqual(app.selectbox(key="selected_plant").value, plant['id'])
            self.assertEqual(app.session_state['_main_tab_target'], '내 정원')
            self.assertEqual(app.session_state['comparison_trial']['id'], trial_id)
            self.assertEqual(app.text_input(key='plant_name').value, '')
            api.assert_not_called()
            comparison_api.assert_not_called()

    def test_suggestion_execution_observation_and_next_analysis_are_connected(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.api_key", return_value="local-test-key"), \
                patch("plant_care.ai_ui.analyze", return_value=(RESULT, {})) as api:
            store = PlantStore(folder)
            plant = store.add_plant("몬스테라")
            from plant_care.gemini import analysis_context
            store.add_analysis(plant, "test-model", analysis_context(store, plant, "첫 질문", False), RESULT, {})
            sid = store.list_suggestions(plant)[0]['id']
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.selectbox(key="selected_plant").select(plant).run()
            app.button(key=f"analysis_suggestion_{sid}").click().run()
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(app.session_state[f"plant_tabs_{plant}"], "관리 기록")
            self.assertEqual(app.selectbox(key=f"care_suggestion_{plant}").value, sid)
            self.assertIsNone(app.selectbox(key="care_kind").value)
            app.selectbox(key="care_kind").select("observation")
            app.text_area(key="care_notes").set_value("흙이 촉촉해서 물을 주지 않고 관찰했어요")
            click_button(app, "실행 기록 저장")
            self.assertEqual(len(app.exception), 0)
            self.assertIsNotNone(store.list_suggestions(plant)[0]['execution'])
            self.assertEqual(app.radio(key=f"care_mode_{plant}").value, "실행 후 경과")
            app.selectbox(key="care_outcome").select("unchanged")
            app.text_area(key="care_notes").set_value("잎 상태는 비슷해요")
            click_button(app, "경과 기록 저장")
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(store.list_suggestions(plant)[0]['observations'][0]['outcome'], "unchanged")
            self.assertEqual(len(store.list_logs(plant)), 2)
            api.assert_not_called()
            app.text_area(key="ai_state").set_value("지난 관리와 이후 변화를 참고해서 다음 관리를 알려주세요")
            app.checkbox(key="ai_consent").check()
            click_button(app, "Gemini로 분석")
            self.assertEqual(len(app.exception), 0)
            api.assert_called_once()
            context = api.call_args.args[1]
            self.assertEqual(context['previous_suggestions'][0]['execution']['kind'], 'observation')
            self.assertEqual(context['previous_suggestions'][0]['observations'][0]['notes'], '잎 상태는 비슷해요')
            relaunched = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            relaunched.selectbox(key="selected_plant").select(plant).run()
            self.assertEqual(len(relaunched.exception), 0)
            self.assertEqual(store.list_analyses(plant)[0]['input'], context)
            self.assertEqual(len(store.list_logs(plant)), 2)
            api.assert_called_once()

    def test_garden_navigation_preserves_photo_records_and_never_calls_ai(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as api:
            store = PlantStore(folder)
            plant = store.add_plant("사진 있는 식물", photo=test_photo_bytes())
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            self.assertEqual(app.selectbox(key="selected_plant").value, -1)
            self.assertEqual(len(app.exception), 0)
            app.button(key=f"open_plant_{plant}").click().run()
            self.assertEqual(app.selectbox(key="selected_plant").value, plant)
            self.assertEqual(len(app.exception), 0)
            self.assertEqual([tab.label for tab in app.tabs], ["내 정원", "한눈에 보기", "관리 기록", "AI 분석", "케어 일정", "새 식물", "AI 비교"])
            app.button(key="back_to_garden").click().run()
            self.assertEqual(app.selectbox(key="selected_plant").value, -1)
            app.button(key="garden_add").click().run()
            self.assertEqual(app.session_state['_main_tab_target'], '새 식물')
            self.assertTrue(store.photo_path(store.get_plant(plant)["photo_path"]).is_file())
            api.assert_not_called()

    def test_ai_requires_consent_saves_once_and_survives_relaunch(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.api_key", return_value="local-test-key"), \
                patch("plant_care.ai_ui.analyze", return_value=(RESULT, {"total_tokens": 100})) as api:
            store = PlantStore(folder)
            plant = store.add_plant("몬스테라")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.selectbox(key="selected_plant").select(plant).run()
            app.text_area(key="ai_state").set_value("잎이 처져요")
            click_button(app, "Gemini로 분석")
            api.assert_not_called()
            self.assertEqual(len(app.error), 1)
            app.checkbox(key="ai_consent").check()
            click_button(app, "Gemini로 분석")
            self.assertEqual(len(app.exception), 0)
            api.assert_called_once()
            self.assertEqual(len(store.list_analyses(plant)), 1)
            app.run()
            api.assert_called_once()
            relaunched = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            relaunched.selectbox(key="selected_plant").select(plant).run()
            self.assertEqual(len(relaunched.exception), 0)
            self.assertTrue(any("직접 요청" in item.label for item in relaunched.expander))
            api.assert_called_once()

    def test_missing_api_key_disables_analysis(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.api_key", return_value=""), patch("plant_care.ai_ui.analyze") as api:
            PlantStore(folder).add_plant("몬스테라")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.selectbox(key="selected_plant").select(1).run()
            self.assertTrue(next(button for button in app.button if button.label == "Gemini로 분석").disabled)
            self.assertEqual(len(app.exception), 0)
            api.assert_not_called()

    def test_failed_api_does_not_store_analysis(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.api_key", return_value="test-key"), \
                patch("plant_care.ai_ui.analyze", side_effect=AnalysisError("무료 한도 초과")) as api:
            store = PlantStore(folder)
            store.add_plant("몬스테라")
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.selectbox(key="selected_plant").select(1).run()
            app.text_area(key="ai_state").set_value("잎이 처져요")
            app.checkbox(key="ai_consent").check()
            click_button(app, "Gemini로 분석")
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(app.error), 1)
            self.assertEqual(store.list_analyses(1), [])
            api.assert_called_once()

    def test_registration_recording_and_relaunch(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}):
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            self.assertEqual(len(app.exception), 0)
            app.text_input(key="plant_name").set_value("테스트 몬스테라")
            app.text_input(key="plant_species").set_value("몬스테라")
            click_button(app, "식물 등록")
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(PlantStore(folder).list_plants()), 1)
            app.text_area(key="care_notes").set_value("첫 물주기 기록")
            click_button(app, "기록 저장")
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(PlantStore(folder).list_logs(1)[0]["notes"], "첫 물주기 기록")
            app.selectbox(key="care_kind").select("observation")
            app.selectbox(key="care_outcome").select("improved")
            app.text_area(key="care_notes").set_value("잎 상태가 나아졌다")
            click_button(app, "기록 저장")
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(PlantStore(folder).list_logs(1)[0]["outcome"], "improved")
            relaunched = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            relaunched.selectbox(key="selected_plant").select(1).run()
            self.assertEqual(len(relaunched.exception), 0)
            self.assertEqual(len(PlantStore(folder).list_logs(1)), 2)

    def test_blank_registration_shows_error_without_creating_record(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}):
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            click_button(app, "식물 등록")
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(len(app.error), 1)
            self.assertEqual(PlantStore(folder).list_plants(), [])

    def test_species_can_be_marked_tentative_without_changing_history(self):
        from plant_care.time_utils import today_in_seoul
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}):
            store = PlantStore(folder)
            plant = store.add_plant('집 식물 1')
            log_id = store.add_log(plant, 'observation', today_in_seoul(), notes='녹색 잎')
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.button(key=f'open_plant_{plant}').click().run()
            app.text_input(key=f'edit_species_value_{plant}').set_value('피라칸다속 추정')
            click_button(app, '종류 저장')
            self.assertEqual(len(app.exception), 0)
            self.assertEqual(PlantStore(folder).get_plant(plant)['species'], '피라칸다속 추정')
            self.assertEqual(PlantStore(folder).list_logs(plant)[0]['id'], log_id)
            self.assertEqual(PlantStore(folder).list_analyses(plant), [])

    def test_registration_validation_keeps_optional_fields_and_success_resets_them(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"PLANT_CARE_DATA_DIR": folder, "STORAGE_BACKEND": "local"}), \
                patch("plant_care.ai_ui.analyze") as ai, patch("plant_care.ai_ui.fetch_weather") as weather:
            app = AppTest.from_file(str(APP_PATH)).run(timeout=15)
            app.text_input(key='plant_species').set_value('몬스테라')
            app.text_input(key='plant_location').set_value('거실 창가')
            app.text_area(key='plant_notes').set_value('처음 만난 날의 메모\n' + '긴 메모 ' * 100)
            click_button(app, '식물 등록')
            self.assertEqual(PlantStore(folder).list_plants(), [])
            self.assertEqual(app.text_input(key='plant_location').value, '거실 창가')
            self.assertTrue(app.text_area(key='plant_notes').value.startswith('처음 만난 날의 메모\n'))
            saved_notes = app.text_area(key='plant_notes').value.strip()
            app.text_input(key='plant_name').set_value('새로운 초록')
            click_button(app, '식물 등록')
            self.assertEqual(len(app.exception), 0)
            store = PlantStore(folder)
            plant = store.list_plants()[0]
            self.assertEqual((plant['species'], plant['location'], plant['notes']), ('몬스테라', '거실 창가', saved_notes))
            self.assertEqual(app.session_state['selected_plant'], plant['id'])
            for key in ('plant_name', 'plant_species', 'plant_location', 'plant_notes'):
                self.assertEqual(app.session_state[key], '')
            self.assertEqual(app.session_state['_registration_photo_generation'], 1)
            self.assertEqual(store.list_logs(plant['id']), [])
            self.assertEqual(store.list_schedules(plant['id']), [])
            ai.assert_not_called()
            weather.assert_not_called()


if __name__ == "__main__":
    unittest.main()
