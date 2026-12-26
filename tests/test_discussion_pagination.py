"""Tests for complete discussion listings."""

from e3_sdk.core.errors import MoodleError
from e3_sdk.domains.announcements import (
    get_all_announcements,
    get_course_announcements,
    get_site_news,
)
from e3_sdk.domains.materials import get_course_materials
from e3_sdk.domains.teaching import get_assignment_teaching_bundle, get_enrolled_roster


def test_site_news_can_read_all_pages_and_filter_expired():
    class Client:
        def call(self, function, params):
            assert function == "mod_forum_get_forum_discussions"
            pages = [
                [{"id": 1, "timeend": 1}, {"id": 2}],
                [{"id": 3}],
            ]
            return {"discussions": pages[params["page"]]}

    news = get_site_news(Client(), perpage=2, include_posts=False, all_pages=True)
    assert [item["id"] for item in news] == [2, 3]


def test_get_all_announcements_all_pages_batches_by_page():
    class Client:
        base_url = "https://e3.example"

        def __init__(self):
            self.batches = []

        def call(self, function, params):
            assert function == "mod_forum_get_forums_by_courses"
            return [
                {"id": 10, "course": 1, "type": "news", "name": "News 1", "cmid": 100},
                {"id": 20, "course": 2, "type": "news", "name": "News 2", "cmid": 200},
            ]

        def call_many_safe(self, requests_list):
            self.batches.append(list(requests_list))
            out = []
            for fn, params in requests_list:
                assert fn == "mod_forum_get_forum_discussions"
                fid, page = params["forumid"], params["page"]
                if fid == 10 and page == 0:
                    out.append({"ok": True, "data": {"discussions": [{"id": 1}, {"id": 2}]}})
                elif fid == 10 and page == 1:
                    out.append({"ok": True, "data": {"discussions": [{"id": 3}]}})
                elif fid == 20 and page == 0:
                    out.append({"ok": True, "data": {"discussions": [{"id": 4}]}})
                else:
                    out.append({"ok": True, "data": {"discussions": []}})
            return out

    client = Client()
    discs = get_all_announcements(
        client,
        course_ids=[1, 2],
        perpage=2,
        include_posts=False,
        filter_expired=False,
        all_pages=True,
    )
    assert sorted(d["id"] for d in discs) == [1, 2, 3, 4]
    assert len(client.batches) == 2
    assert [p["forumid"] for _, p in client.batches[0]] == [10, 20]
    assert [p["forumid"] for _, p in client.batches[1]] == [10]


def test_get_course_announcements_batches_multiple_forums():
    class Client:
        base_url = "https://e3.example"

        def __init__(self):
            self.batch_calls = 0

        def call(self, function, params):
            assert function == "mod_forum_get_forums_by_courses"
            return [
                {"id": 10, "course": 1, "type": "news", "name": "News", "cmid": 100},
                {"id": 11, "course": 1, "type": "qanda", "name": "Q&A", "cmid": 101},
            ]

        def call_many_safe(self, requests_list):
            self.batch_calls += 1
            return [
                {"ok": True, "data": {"discussions": [{"id": p["forumid"] * 10}]}}
                for _, p in requests_list
            ]

    client = Client()
    data = get_course_announcements(
        client, 1, include_posts=False, include_qa=True, filter_expired=False
    )
    assert client.batch_calls == 1
    assert sorted(d["id"] for d in data["discussions"]) == [100, 110]


def test_get_course_materials_batches_contents_and_folders():
    class Client:
        base_url = "https://e3.example"

        def __init__(self):
            self.batch_calls = []

        def call_many_safe(self, requests_list):
            self.batch_calls.append([fn for fn, _ in requests_list])
            return [
                {"ok": True, "data": []},
                {"ok": True, "data": {"folders": []}},
            ]

    client = Client()
    mat = get_course_materials(client, 42)
    assert mat.course_id == 42
    assert client.batch_calls == [["core_course_get_contents", "mod_folder_get_folders_by_courses"]]


def test_teaching_roster_and_bundle_batch_and_degrade_gradable():
    class Client:
        def __init__(self):
            self.batch_calls = []

        def call_many_safe(self, requests_list):
            names = [fn for fn, _ in requests_list]
            self.batch_calls.append(names)
            out = []
            for fn in names:
                if fn == "core_grades_get_gradable_users":
                    out.append({"ok": False, "error": MoodleError("forbidden", errorcode="nopermissions")})
                elif fn == "core_enrol_get_enrolled_users":
                    out.append({"ok": True, "data": [{"id": 7, "fullname": "Alice"}]})
                elif fn == "mod_assign_list_participants":
                    out.append({"ok": True, "data": [{"id": 7, "fullname": "Alice"}]})
                else:
                    out.append({"ok": True, "data": {"assignments": []}})
            return out

    client = Client()
    roster = get_enrolled_roster(client, 42)
    assert [u["id"] for u in roster] == [7]
    bundle = get_assignment_teaching_bundle(client, 42, 99, fetch_statuses=False)
    assert [p["id"] for p in bundle["participants"]] == [7]
    assert client.batch_calls == [
        ["core_enrol_get_enrolled_users", "core_grades_get_gradable_users"],
        [
            "mod_assign_get_submissions",
            "mod_assign_get_grades",
            "mod_assign_get_user_mappings",
            "mod_assign_list_participants",
            "core_grades_get_gradable_users",
        ],
    ]
