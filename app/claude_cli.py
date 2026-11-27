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
    if "login" in last_err.lower() or "auth" in last_err.lower():
        last_err += "\n→ Lance `claude` dans un terminal pour te connecter."
    raise ClaudeError(last_err[:800] or "Erreur inconnue de Claude Code")


def _extract_result(stdout: str) -> str:
    try:
        data = json.loads(stdout)
    except ValueError:
        return stdout.strip()
    if isinstance(data, dict):
        if data.get("is_error"):
            raise ClaudeError(str(data.get("result") or data))
        return str(data.get("result", ""))
    return stdout.strip()


def parse_json(text: str):
    """Extrait l'objet JSON d'une réponse (tolère ```json ... ``` et du texte autour)."""
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else text[text.find("{"): text.rfind("}") + 1]
    if not candidate:
        raise ValueError("Aucun JSON dans la réponse")
    return json.loads(candidate)
