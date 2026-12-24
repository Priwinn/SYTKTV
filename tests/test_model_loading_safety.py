"""Downloaded model configs and checkpoints must not be able to run code."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from backend.services.separator import weights

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def _write(text):
    handle, path = tempfile.mkstemp(suffix=".yaml")
    with os.fdopen(handle, "w", encoding="utf-8") as f:
        f.write(text)
    return path


@unittest.skipIf(yaml is None, "PyYAML not installed")
class ConfigLoaderTests(unittest.TestCase):
    def _load(self, text):
        path = _write(text)
        self.addCleanup(os.remove, path)
        return weights._load_config(path)

    def test_tuples_including_nested(self):
        cfg = self._load(
            "model:\n  sizes: !!python/tuple [2, 4]\n"
            "  nested: !!python/tuple\n    - !!python/tuple [1, 2]\n    - [3]\n"
        )
        self.assertEqual(
            cfg["model"], {"sizes": (2, 4), "nested": ((1, 2), [3])}
        )

    def test_other_python_tags_are_rejected(self):
        for text in (
            "a: !!python/object/apply:os.system ['echo unsafe']\n",
            "a: !!python/name:os.system\n",
        ):
            with self.assertRaises(yaml.constructor.ConstructorError):
                self._load(text)

    def test_global_safe_loader_is_unchanged(self):
        self._load("a: !!python/tuple [1]\n")
        with self.assertRaises(yaml.constructor.ConstructorError):
            yaml.safe_load("a: !!python/tuple [1]\n")


class CheckpointAndDownloadTests(unittest.TestCase):
    def test_checkpoint_loads_weights_only_and_unwraps_state_dict(self):
        torch = mock.Mock()
        torch.load.return_value = {"state_dict": {"w": 1}, "epoch": 3}
        with mock.patch.dict(sys.modules, {"torch": torch}):
            self.assertEqual(weights._load_checkpoint("m.ckpt"), {"w": 1})
        torch.load.assert_called_once_with(
            "m.ckpt", map_location="cpu", weights_only=True
        )

    def test_every_model_downloads_a_fixed_revision(self):
        self.assertEqual(set(weights._REVISIONS), set(weights._USABLE))
        for name in weights._USABLE:
            hub = mock.Mock()
            hub.hf_hub_download.return_value = "unused"
            with tempfile.TemporaryDirectory() as d, \
                    mock.patch.dict(sys.modules, {"huggingface_hub": hub}), \
                    mock.patch.dict(os.environ), \
                    mock.patch.object(weights.os, "replace"):
                weights._ensure_weights(name, d)
            self.assertEqual(hub.hf_hub_download.call_count, 2)
            for call in hub.hf_hub_download.call_args_list:
                self.assertRegex(call.kwargs["revision"], r"^[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
