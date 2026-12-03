"""Check a bounded submission against the trusted task catalog using Lean."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

TOOLCHAIN = "leanprover/lean4:v4.8.0"
CATALOG = Path(__file__).resolve().parents[1] / "catalog.json"
ALLOWED_AXIOMS = {"propext", "Quot.sound", "Classical.choice"}
IDENTIFIER = r"[A-Za-z][A-Za-z0-9_]{0,40}"
SIMPLE_TACTICS = {"assumption", "constructor", "contradiction", "decide", "omega", "rfl", "simp", "trivial"}
MAX_BYTES = 16 * 1024


class InvalidArtifact(ValueError):
    pass


def strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidArtifact("A JSON field was supplied twice.")
        result[key] = value
    return result


def proof_body(proof, task):
    if not isinstance(proof, str):
        raise InvalidArtifact("Supply the proof as a Lean tactic block beginning with by.")
    # Allow either compact 'by omega' or a multiline sequence. Reconstruct lines;
    # no user-controlled indentation or unrecognized commands reach Lean.
    match = re.fullmatch(r"by\s+(.+)", proof.strip(), re.DOTALL)
    if not match:
        raise InvalidArtifact("Begin the proof with by and provide at least one tactic.")
    lines = [line.strip() for line in match[1].splitlines() if line.strip()]
    if not 1 <= len(lines) <= 48:
        raise InvalidArtifact("Use 1–48 tactic lines.")
    trusted = set(re.findall(IDENTIFIER, task["lean"]["statement"]))
    globals_ = set(re.findall(r"\bdef\s+(" + IDENTIFIER + ")", task["lean"].get("prelude", "")))
    if "code" in task:
        globals_.add(task["code"]["name"])
    globals_.update(task.get("parameters", []))
    for line in lines:
        words = line.split()
        if line in SIMPLE_TACTICS:
            continue
        if words[0] == "intro" and 2 <= len(words) <= 12 and all(re.fullmatch(IDENTIFIER, w) for w in words[1:]):
            trusted.update(words[1:])
            continue
        if len(words) == 2 and words[0] == "exact" and words[1] in trusted:
            continue
        if len(words) == 2 and words[0] == "unfold" and words[1] in globals_:
            continue
        simp = re.fullmatch(r"simp\s+\[(" + IDENTIFIER + r"(?:,\s*" + IDENTIFIER + r")*)\]", line)
        if simp and set(map(str.strip, simp[1].split(","))) <= globals_:
            continue
        raise InvalidArtifact("Unsupported proof step. Use a documented tactic, on its own line.")
    return "by\n" + "\n".join("  " + line for line in lines)


def arithmetic(expression, args):
    if not isinstance(expression, str) or not 1 <= len(expression) <= 160 or not expression.isascii():
        raise InvalidArtifact("Use an ASCII arithmetic expression of up to 160 characters.")
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9_]*|[0-9]+|[^\s]", expression)
    # This grammar has only bounded identifiers, naturals and binary arithmetic.
    # Parenthesize the result to prevent tokens from escaping their expression.
    operands, balance = True, 0
    for token in tokens:
        if operands and token == "(":
            balance += 1
        elif operands and (token in args or re.fullmatch(r"0|[1-9][0-9]{0,3}", token)):
            operands = False
        elif not operands and token == ")" and balance > 0:
            balance -= 1
        elif not operands and token in {"+", "-", "*", "/", "%"}:
            operands = True
        else:
            raise InvalidArtifact("Use the function arguments, small naturals, parentheses and arithmetic operators.")
    if operands or balance or len(tokens) > 48:
        raise InvalidArtifact("Supply a complete expression with balanced parentheses and at most 48 tokens.")
    return "(" + " ".join(tokens) + ")"


def source_for(task, artifact):
    try:
        size = len(artifact.encode()) if isinstance(artifact, str) else 0
    except UnicodeEncodeError:
        raise InvalidArtifact("Supply valid UTF-8 text.") from None
    if not 1 <= size <= MAX_BYTES:
        raise InvalidArtifact("The artifact must be 1–16384 UTF-8 bytes.")
    definition = ""
    if task["kind"] == "Lean proof":
        proof = artifact
    else:
        try:
            data = json.loads(artifact, object_pairs_hook=strict_object)
        except (ValueError, RecursionError):
            raise InvalidArtifact("Submit a valid JSON object with the documented fields.") from None
        if not isinstance(data, dict):
            raise InvalidArtifact("Submit a JSON object.")
        if task["kind"] == "Parameters":
            if set(data) != {"values", "proof"} or not isinstance(data["values"], dict):
                raise InvalidArtifact("Include exactly values (an object) and proof (a Lean tactic block).")
            values = data["values"]
            if set(values) != set(task["parameters"]):
                raise InvalidArtifact("The values object must contain exactly the task's named parameters.")
            # Keep evaluation of finite powers bounded as well as subject to Lean's
            # memory/heartbeat limits. Every parameter task specifies its own bounds.
            for name in task["parameters"]:
                low, high = task.get("bounds", {}).get(name, [0, 16])
                number = values[name]
                if type(number) is not int or not low <= number <= high:
                    raise InvalidArtifact(f"{name} must be a whole number from {low} through {high}.")
                definition += f"def {name} : Nat := {number}\n"
        elif task["kind"] == "Verified code":
            if set(data) != {"expression", "proof"}:
                raise InvalidArtifact("Include exactly expression and proof.")
            code, expression = task["code"], data["expression"]
            result = code.get("returns", "Nat")
            if result == "Bool":
                if not isinstance(expression, str) or len(expression) > 180:
                    raise InvalidArtifact("Supply a Boolean comparison using decide.")
                if expression.strip() in {"true", "false"}:
                    body = expression.strip()
                else:
                    cmp_ = re.fullmatch(r"decide\s*\(\s*(.*?)\s*(<=|>=|!=|≤|≥|≠|[=<>])\s*(.*?)\s*\)", expression.strip())
                    if not cmp_:
                        raise InvalidArtifact("Use decide (left < right) or another documented comparison.")
                    op = {"<=": "≤", ">=": "≥", "!=": "≠"}.get(cmp_[2], cmp_[2])
                    body = f"decide ({arithmetic(cmp_[1], code['args'])} {op} {arithmetic(cmp_[3], code['args'])})"
            elif result == "Nat":
                body = arithmetic(expression, code["args"])
            else:
                raise RuntimeError("Unknown trusted code return type.")
            args = " ".join(f"({arg} : Nat)" for arg in code["args"])
            definition = f"def {code['name']} {args} : {result} := {body}\n"
        else:
            raise RuntimeError("Unknown trusted artifact kind.")
        proof = data["proof"]
    lean = task["lean"]
    return ("import Lean\nset_option maxHeartbeats 100000\nset_option maxRecDepth 1024\n"
            "set_option linter.unusedVariables false\n" + definition + "\n" + lean.get("prelude", "")
            + "\n" + lean["statement"] + " := " + proof_body(proof, task) + "\n#print axioms submission\n")


def lean_command():
    if os.environ.get("CHECKER_DOCKER_IMAGE"):
        # The runner provisions an image containing the pinned Linux toolchain.
        # The container has no mounts, network, capabilities, credentials or job metadata.
        return ["docker", "run", "--rm", "-i", "--network=none", "--read-only",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
                "--pids-limit=32", "--memory=704m", "--memory-swap=704m", "--cpus=1",
                os.environ["CHECKER_DOCKER_IMAGE"], "/opt/lean/bin/lean"]
    return [os.environ.get("LEAN_BIN") or shutil.which("lean") or "lean"]


def verify(task_id, artifact):
    catalog = json.loads(CATALOG.read_text())
    tasks = catalog["tasks"] if isinstance(catalog, dict) else catalog
    task = next((entry for entry in tasks if entry["id"] == task_id), None)
    if task is None:
        return "error", "The checker does not have this task revision."
    try:
        source = source_for(task, artifact)
    except InvalidArtifact as exc:
        return "rejected", str(exc)

    command = lean_command()
    # env is intentionally constructed from scratch. In particular BOARD_URL,
    # CHECKER_TOKEN and GitHub workflow credentials are not inherited.
    env = {"PATH": os.defpath + ":/usr/local/bin:/opt/homebrew/bin", "LANG": "C.UTF-8"}
    with tempfile.TemporaryDirectory() as temp_dir:
        opts = dict(cwd=temp_dir, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    encoding="utf-8", errors="replace", timeout=35)
        try:
            version = subprocess.run(command + ["--version"], **opts)
            if version.returncode or not re.search(r"Lean \(version 4\.8\.0,", version.stdout):
                return "error", "Pinned Lean 4.8.0 is unavailable."
            proc = subprocess.run(command + ["-j1", "-M512", "-T200000", "--stdin"], input=source, **opts)
        except OSError:
            return "error", "The checker could not start the pinned Lean toolchain."
        except subprocess.TimeoutExpired:
            return "error", "The checker exceeded its execution time limit."
    if proc.returncode:
        # Docker/OS failure is infrastructure failure, not a proof rejection.
        if proc.returncode < 0 or proc.returncode >= 125 or "error:" not in proc.stdout:
            return "error", "The Lean process could not finish checking this submission."
        diagnostic = proc.stdout.partition("error:")[2].strip().split("\n\n")[0].split("\n'submission'")[0][:650]
        return "rejected", diagnostic or "Lean could not prove the fixed task statement."
    if "warning:" in proc.stdout:
        return "rejected", "Lean emitted a warning while checking the proof."
    match = re.search(r"^'submission' depends on axioms: \[([^\]]*)\]\s*$", proc.stdout, re.M)
    no_axioms = re.search(r"^'submission' does not depend on any axioms\s*$", proc.stdout, re.M)
    if no_axioms:
        return "verified", "Lean 4.8.0 checked the fixed statement without axioms."
    if not match:
        return "error", "Lean returned no readable axiom report."
    axioms = set(map(str.strip, match[1].split(",")))
    if not axioms <= ALLOWED_AXIOMS:
        return "rejected", "The proof depends on an axiom outside the board's allowlist."
    return "verified", "Lean 4.8.0 checked the fixed statement. Axioms: " + ", ".join(sorted(axioms)) + "."


if __name__ == "__main__":
    try:
        job = json.loads(sys.stdin.buffer.read(2 * MAX_BYTES + 512))
        status, detail = verify(job["taskId"], job["artifact"])
    except (ValueError, KeyError, TypeError):
        status, detail = "error", "Expected a JSON request containing taskId and artifact."
    print(json.dumps({"status": status, "detail": detail, "toolchain": TOOLCHAIN}))
