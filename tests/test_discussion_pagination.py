"""Tests for complete discussion listings."""

from e3_sdk.domains.announcements import get_site_news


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
