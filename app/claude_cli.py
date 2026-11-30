"""Appel de Claude via la CLI Claude Code (`claude -p`), avec l'abonnement de l'utilisateur."""
import json
import re
import shlex
import shutil
import subprocess
import tempfile

INSTALL_HINT = ("Claude Code CLI introuvable. Installe-le avec `npm install -g @anthropic-ai/claude-code` "
                "puis lance `claude` une fois dans un terminal pour te connecter à ton compte.")


class ClaudeError(Exception):
    pass


class ClaudeLimitError(ClaudeError):
    """Limite d'usage, surcharge ou erreur temporaire de l'API : à réessayer plus tard."""


_LIMIT_HINTS = ("limit", "rate", "overloaded", "529", "429", "quota", "api_error", "try again", "réessay")


def describe_error(raw: str) -> ClaudeError:
    """Transforme la sortie d'erreur de la CLI (souvent un gros JSON) en message lisible."""
    raw = (raw or "").strip()
    detail = raw
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, dict):
        parts = [str(data.get(k)) for k in ("result", "error", "subtype", "terminal_reason") if data.get(k)]
        detail = " — ".join(dict.fromkeys(parts)) or "erreur sans détail"
    low = detail.lower()
    if any(h in low for h in _LIMIT_HINTS):
        return ClaudeLimitError(f"Claude est temporairement indisponible (limite d'usage ou erreur de l'API : {detail[:200]}). "
                                "Nouvel essai automatique dans 30 minutes.")
    if "login" in low or "auth" in low:
        return ClaudeError(f"{detail[:300]}\n→ Lance `claude` dans un terminal pour te connecter.")
    return ClaudeError(detail[:800] or "Erreur inconnue de Claude Code")


def _base_cmd(settings: dict) -> list[str]:
    cmd = shlex.split(settings.get("claude_command") or "claude")
    if not cmd or not shutil.which(cmd[0]):
        raise ClaudeError(INSTALL_HINT)
    return cmd


def run(prompt: str, settings: dict, timeout: int = 300) -> str:
    """Envoie le prompt (sur stdin) et renvoie le texte de la réponse."""
    cmd = _base_cmd(settings) + ["-p", "--output-format", "json"]
    if settings.get("claude_model"):
        cmd += ["--model", settings["claude_model"]]
    attempts = [cmd + ["--tools", ""], cmd]  # sans outils ; repli si l'option n'existe pas
    last_err = ""
    with tempfile.TemporaryDirectory(prefix="jobswipe-") as cwd:  # dossier vide : rien à lire
        for c in attempts:
            try:
                proc = subprocess.run(c, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=cwd)
            except subprocess.TimeoutExpired:
                raise ClaudeError(f"Claude n'a pas répondu en {timeout} s.")
            if proc.returncode == 0:
                return _extract_result(proc.stdout)
            last_err = (proc.stderr or proc.stdout).strip()
            if "unknown option" not in last_err.lower() and "--tools" not in last_err:
                break
    raise describe_error(last_err)


def _extract_result(stdout: str) -> str:
    try:
        data = json.loads(stdout)
    except ValueError:
        return stdout.strip()
    if isinstance(data, dict):
        if data.get("is_error") or data.get("terminal_reason") == "api_error" or data.get("subtype", "success") != "success":
            raise describe_error(stdout)
        return str(data.get("result", ""))
    return stdout.strip()


def parse_json(text: str):
    """Extrait l'objet JSON d'une réponse (tolère ```json ... ``` et du texte autour)."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else text[text.find("{"): text.rfind("}") + 1]
    if not candidate:
        raise ValueError("Aucun JSON dans la réponse")
    return json.loads(candidate)
