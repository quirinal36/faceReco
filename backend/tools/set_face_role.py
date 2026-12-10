"""등록된 얼굴을 선생님(또는 학생)으로 표시합니다.

선생님 얼굴은 카메라 화면에서 "출석" 대신 "출근" 안내를 받고, 출근은 단말의
로컬 출석 DB 에 기록됩니다. 백엔드가 떠 있다면 실행 후 다시 시작해야 반영됩니다.

    python backend/tools/set_face_role.py leehg teacher
    python backend/tools/set_face_role.py leehg student   # 표시 해제
"""

import json
import os
import sys
import tempfile
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[1] / "data" / "face_database.json"


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[2] not in ("teacher", "student"):
        print(__doc__)
        return 2
    name, role = sys.argv[1], sys.argv[2]
    if DB_PATH.is_symlink():
        print("face_database.json must not be a symbolic link")
        return 1
    data = json.loads(DB_PATH.read_text(encoding="utf-8"))
    matched = [
        face for face in data.get("faces", {}).values()
        if (face.get("metadata") or {}).get("name") == name
    ]
    if not matched:
        print(f"No registered face is named {name!r}")
        return 1
    for face in matched:
        if role == "teacher":
            face["metadata"]["role"] = "teacher"
        else:
            face["metadata"].pop("role", None)

    descriptor, temp_path = tempfile.mkstemp(prefix=".face-database-", suffix=".tmp", dir=DB_PATH.parent)
    os.chmod(temp_path, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, DB_PATH)
    print(f"{len(matched)} face(s) named {name!r} set to {role}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
