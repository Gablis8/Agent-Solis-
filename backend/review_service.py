import datetime
import logging
import os
import re
import shutil
import subprocess

from backend import config_manager
from backend.gemini_client import generate_chat_response

logger = logging.getLogger(__name__)

APPROVED_COMMIT_MESSAGE = "Değişiklik öncesi yedek"
GIT_TIMEOUT = 60
_COMMIT_MSG_MAX = 40

_KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{20,}")


def _redact(text):
    return _KEY_PATTERN.sub("[REDACTED]", str(text))


def _tail(text, length=200):
    text = (text or "").strip().replace("\n", " | ")
    return _redact(text[-length:])


def _run_git(folder, args, timeout=GIT_TIMEOUT):
    """Run a git command securely (no shell) and return structured output."""
    exe = shutil.which("git")
    if not exe:
        return {"ok": False, "error": "Git bulunamadı."}
    try:
        proc = subprocess.run(
            [exe, *args],
            cwd=folder,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError:
        return {"ok": False, "error": "Git bulunamadı."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Git komutu zaman aşımına uğradı."}
    except OSError as e:
        logger.warning("Failed to run git: %s", type(e).__name__)
        return {"ok": False, "error": "Git komutu çalıştırılamadı."}
    return {"ok": True, "proc": proc}


def check_repo(folder):
    """Verify the project folder is actually a Git repository."""
    if not folder or not os.path.isdir(folder):
        return {"ok": False, "error": "Project Folder seçilmemiş."}
    res = _run_git(folder, ["rev-parse", "--is-inside-work-tree"])
    if not res["ok"]:
        return res
    if res["proc"].returncode != 0:
        return {"ok": False, "error": "Bu Project Folder bir Git repository değil."}
    return {"ok": True}


def get_git_state(folder):
    """Gather safe Git context for the fix-prompt generation."""
    state = {"available": False}
    repo = check_repo(folder)
    if not repo["ok"]:
        return state
    state["available"] = True

    branch = _run_git(folder, ["rev-parse", "--abbrev-ref", "HEAD"])
    if branch["ok"] and branch["proc"].returncode == 0:
        state["branch"] = branch["proc"].stdout.strip() or None

    head = _run_git(folder, ["rev-parse", "HEAD"])
    if head["ok"] and head["proc"].returncode == 0:
        state["head"] = head["proc"].stdout.strip() or None

    status = _run_git(folder, ["status", "--short"])
    if status["ok"]:
        lines = [line for line in status["proc"].stdout.splitlines() if line.strip()]
        state["dirty"] = bool(lines)
        state["changed_files"] = len(lines)

    approved = config_manager.get_approved_commit()
    if approved and approved.get("hash"):
        state["approved_commit"] = {
            "hash": approved["hash"],
            "message": approved["message"],
        }
    return state


def create_checkpoint(folder):
    """Run `git add .` then a checkpoint commit.

    On success the commit is stored as the approved checkpoint.
    No destructive git commands are ever run.
    """
    repo = check_repo(folder)
    if not repo["ok"]:
        return {"success": False, "error": repo["error"]}

    add = _run_git(folder, ["add", "."])
    if not add["ok"]:
        return {"success": False, "error": add["error"]}
    if add["proc"].returncode != 0:
        logger.warning("git add failed: %s", _tail(add["proc"].stderr))
        return {"success": False, "error": "Git add başarısız: " + _tail(add["proc"].stderr)}

    commit = _run_git(folder, ["commit", "-m", APPROVED_COMMIT_MESSAGE])
    if not commit["ok"]:
        return {"success": False, "error": commit["error"]}
    if commit["proc"].returncode != 0:
        logger.warning("git commit failed: %s", _tail(commit["proc"].stderr))
        return {
            "success": False,
            "error": "Git commit başarısız: " + _tail(commit["proc"].stderr or commit["proc"].stdout),
        }

    head = _run_git(folder, ["rev-parse", "HEAD"])
    if not head["ok"] or head["proc"].returncode != 0:
        logger.warning("Failed to resolve HEAD after commit")
        return {"success": False, "error": "Commit oluşturuldu ancak hash alınamadı."}

    commit_hash = head["proc"].stdout.strip()
    timestamp = datetime.datetime.now(datetime.timezone.utc).isoformat()

    approved = {
        "hash": commit_hash,
        "message": APPROVED_COMMIT_MESSAGE,
        "timestamp": timestamp,
        "folder": folder,
    }
    config_manager.save_approved_commit(approved)
    logger.info("Approved checkpoint recorded: %s", commit_hash)
    return {"success": True, **approved}


def build_fix_prompt_request(feedback):
    """Build the structured prompt request sent to Gemini.

    Gemini is asked to act as a coding-agent prompt architect and to
    produce a technical fix prompt for the OpenCode agent, never a
    conversational reply.
    """
    folder = config_manager.get_project_folder()
    git_state = get_git_state(folder)

    git_lines = []
    if git_state.get("available"):
        if git_state.get("branch"):
            git_lines.append(f"- Branch: {git_state['branch']}")
        if git_state.get("head"):
            git_lines.append(f"- HEAD: {git_state['head']}")
        if "changed_files" in git_state:
            git_lines.append(f"- Working tree: {git_state['changed_files']} changed file(s)")
        if git_state.get("dirty") is False:
            git_lines.append("- Working tree: clean")
        if git_state.get("approved_commit"):
            cd = git_state["approved_commit"]
            git_lines.append(f"- Last approved checkpoint: {cd['hash']}")
    else:
        git_lines.append("- Git durumu: kullanılamıyor (seçili klasör bir Git repository değil)")

    git_block = "\n".join(git_lines) if git_lines else "(git bilgisi yok)"

    PROMPT = """You are a senior coding-agent prompt architect for the AgentSpace desktop app. \
A user reviewed the current state of the project and is not satisfied. \
Your ONLY job is to produce a concise, technically precise, and directly actionable FIX PROMPT that will be handed to a coding agent (OpenCode). \
Do NOT respond as a chat assistant. Do NOT write "Anladım", "Tabii, yardımcı olayım", "Bu sorunu çözebiliriz", or any chatty/polite filler. \
Do NOT ask clarifying questions as a chat reply; instead analyze the given feedback and produce the most reasonable technical interpretation.

Generate the fix prompt using EXACTLY this structure (keep every section heading):

ROLE
You are a senior software engineer working as a coding agent in this project.

CONTEXT
Facts about the project listed below.

USER FEEDBACK
Original user statement.

PROBLEM ANALYSIS
What the user actually wants, where the problem likely is, and the probable technical cause.

OBJECTIVE
The exact result to achieve.

INVESTIGATION
Which files/modules should be examined first.

IMPLEMENTATION
Concrete changes required.

CONSTRAINTS
- Do not break currently working features.
- Keep the AgentSpace Project Folder architecture unchanged; no "Project File" feature.
- Never expose the API key to the frontend or to logs.
- CMD 1 must keep its real embedded Windows terminal behavior.
- There is no CMD 2 anymore; the right panel is the Review panel.
- Do not break the existing Gemini backend/config system.
- No unnecessary refactoring.
- Do not add new features beyond the requested fix.

TESTING
Which checks must be run after the change.

ACCEPTANCE CRITERIA
The conditions that define success.

If the user feedback is vague, never answer with "please clarify". Infer the most logical technical meaning from the codebase with respect to the context given, and produce an implementable task.

------

PROJECT CONTEXT:
- App: AgentSpace desktop (PySide6 + Qt WebEngine + Python backend)
- Model used by Gemini backend: {model}
- Project Folder: {folder}

GIT STATE:
{git_block}

USER FEEDBACK:
{feedback}

Now produce ONLY the fix prompt (from ROLE through ACCEPTANCE CRITERIA), in the same language as the user feedback when possible.
"""

    return PROMPT.format(
        model=config_manager.get_model(),
        folder=folder,
        git_block=git_block,
        feedback=feedback,
    )


def generate_fix_prompt(feedback):
    """Send the user's feedback to Gemini as a fix-prompt-generation task.

    The result is a technical fix prompt for the OpenCode agent, never a
    chat reply. Returns {"success": True, "prompt": ...} or a safe error.
    """
    feedback = (feedback or "").strip()
    if not feedback:
        return {"success": False, "error": "Feedback boş olamaz."}

    request = build_fix_prompt_request(feedback)
    result = generate_chat_response([{"role": "user", "content": request}])
    if not result["success"]:
        return result

    prompt = (result.get("text") or "").strip()
    if not prompt:
        return {"success": False, "error": "Gemini boş bir FIX PROMPT döndürdü."}
    return {"success": True, "prompt": prompt}