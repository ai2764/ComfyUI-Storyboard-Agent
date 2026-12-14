import io
import json
import unittest
from unittest.mock import patch

from storyboard_unload import _targets, unload_enabled, unload_llm


class UnloadTests(unittest.TestCase):
    def test_opt_in(self):
        self.assertFalse(unload_enabled({}))
        with self.assertRaises(ValueError):
            unload_enabled({"unload_before_generation": "false"})

    def test_specific_instances_only(self):
        models = [{"key": "shared", "loaded_instances": [{"id": "a"}, {"id": "b"}]},
                  {"key": "other", "loaded_instances": []}]
        self.assertEqual(_targets(models, {"b", "other"}), ["b"])
        with self.assertRaises(ValueError):
            _targets(models, {"shared"})

    @patch("storyboard_unload.urllib.request.build_opener")
    def test_native_api(self, opener):
        models = [{"key": name, "loaded_instances": [{"id": name + "-1"}]}
                  for name in ("vision", "unrelated")]
        http = opener.return_value.open
        http.side_effect = [io.BytesIO(json.dumps({"models": models}).encode()),
                            io.BytesIO(b'{"instance_id":"vision-1"}')]
        unload_llm({"base_url": "http://localhost:1234/proxy/v1/",
                    "vision_model": "vision", "text_model": "vision"}, lambda _: None)
        get, post = [call.args[0] for call in http.call_args_list]
        self.assertEqual(get.full_url, "http://localhost:1234/proxy/api/v1/models")
        self.assertEqual(post.full_url, get.full_url + "/unload")
        self.assertEqual(json.loads(post.data), {"instance_id": "vision-1"})
