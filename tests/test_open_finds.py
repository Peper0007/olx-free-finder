"""The «is it still online?» check must not re-read the whole finds collection every hour."""
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from finder import remote
from finder.common import Ad


class Snap:
    def __init__(self, i, d): self.id, self._d, self.exists = i, d, d is not None
    def to_dict(self): return dict(self._d)


class Ref:
    def __init__(self, db, i): self.db, self.id = db, i
    def set(self, v, merge=False): self.db.docs.setdefault(self.id, {}).update(v)


class DB:
    def __init__(self, docs): self.docs, self.reads, self.queries = docs, 0, 0
    def collection(self, name): return self
    def document(self, i): return Ref(self, i)
    def where(self, f, op, v):
        self.queries += 1
        self.hit = [Snap(k, d) for k, d in self.docs.items() if d.get("score", 0) >= v]
        return self
    def stream(self):
        self.reads += len(self.hit)
        return self.hit
    def get_all(self, refs):
        self.reads += len(refs)
        return [Snap(r.id, self.docs.get(r.id)) for r in refs]


def doc(score, status=None, days=1):
    d = {"score": score, "url": "u", "source": "olx", "analyzed_at": datetime.fromtimestamp(time.time() - days * 86400, timezone.utc)}
    return {**d, "status": status} if status else d


def test_seeded_once_then_cheap():
    db = DB({"a": doc(8), "b": doc(7, "skip"), "old": doc(9, days=20), "low": doc(2)})
    with mock.patch.object(remote, "_client", lambda: db), mock.patch.object(remote, "CACHE", {}), \
         mock.patch.object(remote, "OPEN_MIN_SCORE", 6):
        assert [x["id"] for x in remote.load_open_finds(6)] == ["a"]
        remote.mark_checked("a", True)
        reads = db.reads
        assert remote.load_open_finds(6) == [] and db.queries == 1 and db.reads == reads  # nothing due → no reads
        remote.save_find(Ad("olx", "5", "t", "u5"), {"score": 9}, False, None)
        remote.save_find(Ad("olx", "6", "t", "u6"), {"score": 1}, False, None)
        assert [x["url"] for x in remote.load_open_finds(6)] == ["u5"] and db.queries == 1
        db.docs["olx_5"]["status"] = "taken"
        assert remote.load_open_finds(6) == [] and "olx_5" not in remote.CACHE["open"]["v"]


def test_gone_leaves_the_list_and_quota_error_is_harmless():
    db = DB({"a": doc(8)})
    with mock.patch.object(remote, "_client", lambda: db), mock.patch.object(remote, "CACHE", {}):
        remote.load_open_finds(6)
        remote.mark_checked("a", False)
        assert remote.CACHE["open"]["v"] == {} and db.docs["a"]["status"] == "gone"
    with mock.patch.object(remote, "_client", lambda: mock.Mock(collection=mock.Mock(side_effect=RuntimeError("429")))), \
         mock.patch.object(remote, "CACHE", {}):
        assert remote.load_open_finds(6) == [] and remote.CACHE["open"]["seeded"] is False
