import secrets
import time
import uuid

from src import activity_store
from web.cluster_protocol import Exchange, PublisherFinding, Register, Report, WatchList, WatchUser, WorkAssignments
from web.cluster_store import ClusterStore


def test_invalid_page_needs_three_spaced_checks_and_blocks_reimport(isolated_home, monkeypatch):
    key = "123456789012345678"
    item = {"dynamic_id": key, "lottery_type": "转发抽奖"}
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    assert activity_store.append_activities([item]) == 1
    check = activity_store.record_page_check
    assert check(key, readable=False) == 0
    assert key in activity_store.blocked_activity_ids()
    now += 901
    assert check(key, readable=False, missing=True) == 1
    assert check(key, readable=False, missing=True) == 1
    assert check(key, readable=True) == 0
    for count in range(1, 4):
        assert activity_store.activity_exists(key)
        assert check(key, readable=False, missing=True) == count
        now += 301
    assert not activity_store.activity_exists(key)
    assert activity_store.append_activities([item]) == 0
    activity_store.replace_all_activities([item])
    assert not activity_store.activity_exists(key)


def test_separate_source_routes_then_shared_platform_search(tmp_path):
    store = ClusterStore(tmp_path)
    host = store.start_host("整理", "http://127.0.0.1:8182")
    registration = Register(name="发布", node=uuid.uuid4().hex, token=secrets.token_hex(32))
    store.register(registration, store.read("invite"))
    member = registration.model_dump()

    def exchange(node, **options):
        return store.exchange(Exchange(node=node["node"], local_work="idle", video_detection=True,
                                       watch_link_workers=True, **options), node["token"])

    now = int(time.time())
    finding = PublisherFinding(activity="123456789012345678", mid="22", name="发布者", published=now - 10)
    exchange(host, watch_list=WatchList(revision="a" * 32, complete=True, users=[WatchUser(mid="11", name="整理者")]))
    exchange(member, publisher_presets=[finding], publisher_findings=[])
    store.set_work_assignments(WorkAssignments(collection_nodes=[], watch_nodes=[host["node"]],
                                               publisher_nodes=[member["node"]]))
    store.start_watch()
    organizer = exchange(host, work=True).task
    publisher = exchange(member, work=True, publisher_findings=[]).task
    assert (organizer.kind, publisher.kind) == ("watch", "publisher")
    for node, task in ((member, publisher), (host, organizer)):
        exchange(node, report=Report(task_id=task.task_id, lease=task.lease, outcome="done"))
    search = exchange(host, work=True).task
    assert search.kind == "search"
    assert any("整理者（11）" in e["message"] for e in store.status()["events"])


def test_invisible_page_removal_is_scoped_to_account(isolated_home, monkeypatch):
    key = "123456789012345679"
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setattr(activity_store, "get_login_uid", lambda: 42)
    activity_store.append_activities([{"dynamic_id": key, "lottery_type": "转发抽奖"}])
    for _ in range(3):
        activity_store.record_page_check(key, readable=False, missing=True, account_only=True)
        now += 301
    assert key not in {r["dynamic_id"] for r in activity_store.load_activities()}
    activity_store.replace_all_activities(activity_store.load_activities())
    monkeypatch.setattr(activity_store, "get_login_uid", lambda: 43)
    assert key in {r["dynamic_id"] for r in activity_store.load_activities()}
