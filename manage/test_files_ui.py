import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from tkinter import Button, Entry, Frame, Tk, Toplevel

from files_ui import FilesWindow


class FilesWindowTests(unittest.TestCase):
    def test_add_share_saves_configuration_without_starting_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Tk()
            root.withdraw()
            try:
                shared = Path(directory) / "shared"
                shared.mkdir()
                config = {"local_client": {"token": "test-token"}, "remote_server": {}, "files": {}}
                saved = []
                def save(value):
                    saved.append(copy.deepcopy(value))
                host = SimpleNamespace(
                    root=root, config=config, COLORS={"bg": "white", "muted": "gray"},
                    font_title=("Segoe UI", 18), font_mono=("Consolas", 10),
                    _action_button=lambda parent, label, command, variant: Button(parent, text=label, command=command),
                    open_config_editor=lambda: None, apply_persistent_services=lambda: None,
                    log=lambda message: None, post_ui=lambda callback: None)
                panel = FilesWindow(host, Path(directory) / "app", None,
                                    lambda: copy.deepcopy(config), save)
                panel.window.withdraw()
                panel.edit("shares")
                editor = next(child for child in panel.window.winfo_children() if isinstance(child, Toplevel))
                editor.withdraw()
                frame = next(child for child in editor.winfo_children() if isinstance(child, Frame))
                entries = [child for child in frame.winfo_children() if isinstance(child, Entry)]
                for row, value in ((0, "test-share"), (1, str(shared))):
                    entry = next(child for child in entries if int(child.grid_info()["row"]) == row)
                    entry.delete(0, "end")
                    entry.insert(0, value)
                button = next(child for child in frame.winfo_children()
                              if isinstance(child, Button) and child.cget("text") == "Save")
                button.invoke()
                self.assertEqual(saved[0]["files"]["shares"][0]["path"], str(shared))
                # No secrets are stored: they are derived from the FRP token.
                self.assertEqual(saved[0]["files"]["shares"][0]["credentials"], "derived")
                self.assertNotIn("secret_key", saved[0]["files"]["shares"][0])
                self.assertEqual(panel.list.size(), 1)
                self.assertFalse((Path(directory) / "app/runtime/files/frpc.toml").exists())
                root.update_idletasks()
                self.assertLessEqual(panel.window.winfo_reqwidth(), 820)
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
