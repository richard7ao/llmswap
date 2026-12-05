"""Google Gemini CLI.

Evidence (Gemini CLI 0.72.0, read from its bundled source):

* ``GEMINI_CLI_HOME``, when set, replaces the user's home directory; the CLI
  keeps its state in ``<home>/.gemini``. So an account's private home is a
  directory that holds a ``.gemini`` folder.
* The OAuth login is kept in the OS keychain (service ``gemini-cli-oauth``) by
  default, one entry for the whole machine, which cannot hold two accounts.
  With ``GEMINI_FORCE_FILE_STORAGE=true`` it is kept instead in
  ``<home>/.gemini/gemini-credentials.json``, AES-256-GCM encrypted with a key
  derived from the host name and user name, so a copy only opens on the same
  machine and user.
* ``<home>/.gemini/google_accounts.json`` is plain JSON and names the signed-in
  account (``{"active": "<email>", "old": [...]}``).

Consequences: every llmswap Gemini account lives in a private home with file
storage forced, and is used with ``llmswap run gemini <account>``. The default
login sits in the keychain where llmswap does not write, so ``switch`` is not
offered. Gemini reports quota per model per day rather than in a 5-hour
window, so there is no window to warm.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from llmswap.model import Identity
from llmswap.providers.base import ProfileProvider


class GeminiProvider(ProfileProvider):
    id = "gemini"
    display = "Gemini CLI"
    binary = "gemini"
    capabilities = frozenset({"run"})
    home_env = "GEMINI_CLI_HOME"
    extra_env = {"GEMINI_FORCE_FILE_STORAGE": "true"}
    override_env = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI")
    auth_files = (".gemini/gemini-credentials.json", ".gemini/google_accounts.json")
    shared_entries = (".gemini/settings.json", ".gemini/GEMINI.md", ".gemini/commands", ".gemini/extensions")
    switchable = False
    opaque_files = (".gemini/gemini-credentials.json",)
    login_hint = "Gemini opens its sign-in. Choose 'Login with Google', finish in the browser, then type /quit."

    def live_home(self) -> Path:
        env = os.environ.get("GEMINI_CLI_HOME")
        return Path(env) if env else Path.home()

    def read_identity(self, home: Path) -> Identity | None:
        try:
            data = json.loads((home / ".gemini" / "google_accounts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        email = data.get("active") if isinstance(data, dict) else None
        return Identity(email=str(email), kind="oauth") if email else None

    def add(self, *, slot=None):
        from llmswap.providers.base import ProviderError

        raise ProviderError(
            "Gemini CLI keeps its default login in the system keychain, which llmswap does not copy. "
            "Use `llmswap gemini login` to sign in to an account; it is stored in its own home."
        )

    def login_argv(self, *, device: bool) -> list[str]:
        # The CLI signs in on first start; `--prompt-interactive` is not needed
        # because it opens the sign-in chooser when there is no login.
        return ["gemini"]

    def run_spec(self, ref, args):
        spec = super().run_spec(ref, args)
        spec.env.setdefault(self.home_env, str(self.store.home(self._resolve(ref).number)))
        spec.env.update(self.extra_env)
        return spec

    def warm_argv(self, prompt, model):
        raise NotImplementedError
