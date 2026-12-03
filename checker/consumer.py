"""Consume leased submissions without exposing runner credentials to Lean."""
import json
import os
import sys
import time
from urllib import error, parse, request

from verify import TOOLCHAIN, verify


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def api(endpoint, body):
    base = os.environ["BOARD_URL"].rstrip("/")
    url = parse.urlsplit(base)
    if url.scheme != "https" or not url.netloc or url.username or url.password or url.search or url.fragment:
        raise RuntimeError("BOARD_URL must be an HTTPS URL for the board.")
    req = request.Request(base + "/api/checker/" + endpoint, method="POST",
                          headers={"Authorization": "Bearer " + os.environ["CHECKER_TOKEN"],
                                   "Content-Type": "application/json", "Accept": "application/json",
                                   "User-Agent": "Proofwork-Lean-Checker/1"},
                          data=json.dumps(body).encode())
    with request.build_opener(NoRedirect()).open(req, timeout=20) as res:
        return json.load(res)


def main():
    if sys.argv[1:] == ["--pending"]:
        pending = api("pending", {})["pending"]
        if type(pending) is not bool:
            raise RuntimeError("Expected a boolean queue state.")
        # One bounded, typed flag goes into GitHub Actions' step output.
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print("pending=" + str(pending).lower(), file=out)
        print("Queued work found." if pending else "Queue is empty.")
        return
    if sys.argv[1:]:
        raise RuntimeError("Unknown checker arguments.")
    stop_at = time.monotonic() + 8 * 60
    checked = 0
    while checked < 50 and time.monotonic() < stop_at:
        job = api("claim", {})["job"]
        if job is None:
            break
        status, detail = verify(job["taskId"], job["artifact"])
        report = {"id": job["id"], "leaseId": job["leaseId"], "detail": detail, "toolchain": TOOLCHAIN}
        if status == "error":
            report["error"] = True
        else:
            report["verified"] = status == "verified"
        api("report", report)
        print("Reported " + status + ".", flush=True)
        checked += 1
        if status == "error":
            raise RuntimeError("Checker infrastructure failure reported. The board controls retry timing.")
    print(f"Processed {checked} submission(s).")


if __name__ == "__main__":
    try:
        main()
    except error.HTTPError as exc:
        sys.exit(f"Board API returned HTTP {exc.code}.")
    except (error.URLError, OSError):
        sys.exit("Could not reach the board or local checker infrastructure.")
    except (KeyError, ValueError):
        sys.exit("Missing configuration or unexpected board response.")
