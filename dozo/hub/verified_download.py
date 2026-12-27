"""Resume and verify a shared publisher artifact before publishing it under its final name."""
import fcntl
import subprocess


def _download(url, part):
    done = subprocess.run(["curl", "--fail", "--location", "--silent", "--show-error", "--retry", "4",
                           "--continue-at", "-", "--write-out", "%{http_code}", "--output", str(part), url],
                          stdout=subprocess.PIPE, text=True)
    # 416 answers a partial file that already reaches the end of the artifact, and curl exits with 33 when the
    # server cannot resume. Both keep the partial file, and its bytes decide.
    if done.returncode not in (0, 33) and done.stdout.strip() != "416":
        done.check_returncode()


def fetch(url, path, check):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Two operators preparing the same checkpoint can share verified files;
    # only one process is allowed to append to a particular partial download.
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            if check(path):
                return
            raise ValueError("An existing file failed verification: " + str(path))
        part = path.with_suffix(path.suffix + ".partial")
        resumed = part.exists()
        verified = resumed and check(part)
        if not verified:
            _download(url, part)
            verified = check(part)
        if resumed and not verified:
            # Resuming keeps the damaged bytes, so every later call would fail in the same way.
            part.unlink()
            _download(url, part)
            verified = check(part)
        if not verified:
            part.unlink()
            raise ValueError("Downloaded bytes failed verification: " + str(path))
        part.replace(path)
