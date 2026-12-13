import hashlib
import json
from pathlib import Path
import unittest

from PIL import Image

from storyboard_regions import detect
from storyboard_motion import detected_continuation

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class ReleaseTests(unittest.TestCase):
    def test_workflows_start_clean(self):
        for workflow in EXAMPLES.glob("pika*.json"):
            graph = json.loads(workflow.read_text(encoding="utf8"))
            nodes = {n["id"]: n for n in graph["nodes"]}
            node = nodes[1]
            saved = node["widgets_values"][0]
            self.assertEqual(node["widgets_values_named"]["project_json"], saved)
            state = json.loads(saved)
            self.assertFalse(state["project_id"] or state["shot_id"])
            self.assertEqual(state["config"]["base_url"], "http://127.0.0.1:1234/v1")
            self.assertFalse(any("MotionContext" in n["type"] for n in nodes.values()))
            if "with-upscale" in workflow.name:
                self.assertEqual(nodes[1]["outputs"][2]["links"], [nodes[202]["inputs"][0]["link"]])
                self.assertIsNotNone(nodes[202]["inputs"][0]["link"])
            for link, source, slot, target, port, kind in graph["links"]:
                self.assertIn(link, nodes[source]["outputs"][slot]["links"])
                self.assertEqual(link, nodes[target]["inputs"][port]["link"])

    def test_board_carries_the_buckle(self):
        file = EXAMPLES / "the-next-stop.png"
        boxes = [r["box"] for r in detect(file)]
        self.assertEqual(len(boxes), 12)
        with Image.open(file) as board:
            buckle = board.crop(boxes[8]).convert("RGB")
        self.assertEqual(buckle.size, (1672, 941))
        self.assertEqual(hashlib.sha256(buckle.tobytes()).hexdigest()[:16], "d948a4abbe175b82")

    def test_outgoing_label_on_previous_panel(self):
        def check(text, target=3):
            previous = {"incoming_continuation": {"from_shot": target, "evidence": text}}
            return detected_continuation({}, 3, previous=previous)["mode"]
        self.assertEqual(check("CONTINUE INTO 03 - NO CUT"), "previous_shot")
        for text in ("CONTINUE INTO 03", "CONTINUE INTO 04 - NO CUT", "NO CUT", "HARD CUT"):
            self.assertEqual(check(text), "none")
        self.assertEqual(check("CONTINUE INTO 03 - NO CUT", 4), "none")
