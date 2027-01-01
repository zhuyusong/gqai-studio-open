import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gqai_roughcut.editing_knowledge import load_knowledge_base, recommend_rules
from gqai_roughcut.semantic_planner import build_editorial_plan


class EditingKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self._runtime = TemporaryDirectory()
        self.addCleanup(self._runtime.cleanup)
        learned = self.learned = Path(self._runtime.name) / "learned-knowledge.json"
        env = patch.dict(os.environ, {"GQAI_LEARNED_KNOWLEDGE": str(learned)})
        env.start()
        self.addCleanup(env.stop)

    def test_bundled_business_knowledge_is_empty(self):
        knowledge = load_knowledge_base()
        self.assertEqual(knowledge["schema"], "gqai-editorial-knowledge-1.0")
        self.assertEqual(knowledge['sources'], [])
        self.assertEqual(knowledge['rules'], [])
        self.assertEqual(recommend_rules(['core_claim', 'emotion'], limit=20), [])

    def add_test_rules(self, rules):
        self.learned.write_text(json.dumps({'schema':'gqai-learned-editorial-knowledge-1.0',
            'sources':[{'id':'test-source'}], 'rules':[
                {'source_refs':['test-source'], **rule} for rule in rules]}), encoding='utf-8')

    def test_recommendations_combine_baseline_and_semantic_rules(self):
        self.add_test_rules([{'id':'baseline-example','triggers':['always']},
                             {'id':'emotion-example','triggers':['emotion']},
                             {'id':'action-example','triggers':['action']}])
        rules = recommend_rules(["core_claim", "emotion"], limit=20)
        ids = {item["id"] for item in rules}
        self.assertEqual(ids, {'baseline-example', 'emotion-example'})

    def test_result_reports_matched_signals(self):
        self.add_test_rules([{'id':'transition-example','triggers':['transition']}])
        rule = next(item for item in recommend_rules(["transition"], limit=20)
                    if item["id"] == "transition-example")
        self.assertEqual(rule["matched_signals"], ["transition"])

    def test_style_specific_rules_require_the_style_signal(self):
        self.add_test_rules([{'id':'style-example','triggers':['question'],
                             'required_signals':['ip_talking_head']}])
        generic = {item["id"] for item in recommend_rules(["question"], limit=50)}
        styled = {item["id"] for item in recommend_rules(
            ["ip_talking_head", "question"], limit=50)}
        self.assertEqual(generic, set())
        self.assertEqual(styled, {'style-example'})

    def test_semantic_plan_separates_meaning_from_style(self):
        self.add_test_rules([
            {'id':'question-example','triggers':['question'],'required_signals':['ip_talking_head'],
             'effect_intent':'question_punctuation'},
            {'id':'person-example','triggers':['named_person'],'required_signals':['ip_talking_head'],
             'effect_intent':'person_picture_in_picture','effect_preset':'material_video_pip'}])
        segments = [
            {"id": "seg_0000", "start": 0, "end": 2,
             "text": "为什么核心方法叫做心力？"},
            {"id": "seg_0001", "start": 2.2, "end": 4,
             "text": "比如邓亚萍为什么能坚持。"},
        ]
        generic = build_editorial_plan(segments)
        styled = build_editorial_plan(segments, style_profile="ip_talking_head")
        first = styled["segments"][0]
        second = styled["segments"][1]
        self.assertIn("question", first["signals"])
        self.assertIn("core_claim", first["signals"])
        self.assertIn("心力", first["keywords"])
        self.assertIn("question_punctuation", {item["intent"] for item in first["effect_intents"]})
        self.assertIn("named_person", second["signals"])
        self.assertIn("邓亚萍", second["keywords"])
        pip = next(item for item in second["effect_intents"]
                   if item["intent"] == "person_picture_in_picture")
        self.assertEqual(pip["preset"], "material_video_pip")
        self.assertNotIn("question_punctuation", {
            item["intent"] for item in generic["segments"][0]["effect_intents"]
        })

    def test_product_pitch_detects_product_benefit_action_emotion_and_cta(self):
        segments = [
            {"id": "a", "start": 0, "end": 2,
             "text": "VIP 智能体3.0一键全搞定！"},
            {"id": "b", "start": 2.2, "end": 5,
             "text": "用带情绪的声音生成真人口播视频。"},
            {"id": "c", "start": 5.2, "end": 7,
             "text": "企业老板都可以来试一试。"},
        ]
        planned = build_editorial_plan(
            segments, style_profile="ip_talking_head")["segments"]
        self.assertIn("VIP 智能体3.0", planned[0]["keywords"])
        self.assertTrue(
            {"core_claim", "benefit", "function_name"}
            <= set(planned[0]["signals"])
        )
        self.assertTrue(
            {"emotion", "action", "core_concept"}
            <= set(planned[1]["signals"])
        )
        self.assertTrue(
            {"call_to_action", "key_noun"}
            <= set(planned[2]["signals"])
        )


if __name__ == "__main__":
    unittest.main()
