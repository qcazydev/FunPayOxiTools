"""Prepare the mounted BotHost directory before launching Oxi without root."""

import os
import pwd
import sys
from pathlib import Path


def prepare():
    data = Path("/app/data")
    db = data / "oxi.sqlite"
    if os.geteuid() == 0:
        user = pwd.getpwnam("oxi")
        if data.is_symlink() or not data.is_dir():
            raise SystemExit("Ожидался каталог /app/data")
        # Only touch the dedicated volume root and Oxi's own SQLite files.
        for path in (
            data,
            db,
            *(Path(str(db) + ext) for ext in ("-wal", "-shm", "-journal")),
        ):
            if path.is_symlink():
                raise SystemExit(f"Символическая ссылка недопустима: {path}")
            if (path == data or path.is_file()) and path.stat().st_uid != user.pw_uid:
                os.chown(path, user.pw_uid, user.pw_gid, follow_symlinks=False)
        os.setgroups([])
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
        os.environ["HOME"] = user.pw_dir

    os.umask(0o077)
    target = Path(os.getenv("OXI_DATA_DIR") or data)
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = target / db.name
    if not os.access(target, os.W_OK | os.X_OK) or (
        file.exists() and (not file.is_file() or not os.access(file, os.R_OK | os.W_OK))
    ):
        raise SystemExit(
            f"Нет доступа к базе {file}. Проверьте права записи тома для UID {os.geteuid()}."
        )


if __name__ == "__main__":
    prepare()
    os.execvp(sys.argv[1], sys.argv[1:])
