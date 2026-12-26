# `announcements.py`

Read-only forum discovery, course announcements, site news, internal link extraction, and thread reconstruction.

## Upstream Origin

- **EM3 file**: `src/features/announcements/api.ts`
- **Pinned commit**: `bca683c05101d1ab11494aab4adf8e5e6ba99d2d`
- **License**: Apache-2.0 (see repository `LICENSE` and `NOTICE`)

## Public API

- `clean_author(fullname) -> str` — strips NYCU department prefixes (`系所 / 英文縮寫 姓名` -> `姓名`).
- `post_time(discussion) -> int` — returns `max(timestart, created)`.
- `extract_internal_links(html_text, base_url=None) -> list[dict]` — intercepts `/mod/forum/view.php?f=`, `/mod/forum/discuss.php?d=`, `/mod/folder/view.php?id=`, and `/blocks/dcpc_news/news/news_view.php?d=`.
- `reconstruct_threads(posts) -> list[dict]` — rebuilds nested `replies` trees ordered chronologically from `parentid`, promoting orphans to roots.
- `flatten_thread(roots) -> list[dict]` — depth-first flattening of reconstructed threads.
- `get_forums_by_courses(client, course_ids) -> list[dict]` — calls `mod_forum_get_forums_by_courses`.
- `get_forum_discussions(client, forum_id, *, perpage=50, page=0, filter_expired=True, now=None) -> list[dict]` — calls `mod_forum_get_forum_discussions` and filters out discussions past `timeend`.
- `get_discussion_posts(client, discussion_id) -> list[dict]` — calls `mod_forum_get_discussion_posts`, reconstructs threads, cleans author names, and extracts internal links.
- `get_course_announcements(client, course_id, *, include_posts=True, include_qa=True, perpage=50, filter_expired=True) -> dict` — fetches the news forum plus optional `general`/`qanda` forums and batches post fetches via `call_many_safe`.
- `get_all_announcements(client, course_ids=None, *, course_names=None, include_posts=False, include_qa=False, perpage=50, filter_expired=True, all_pages=False, include_test_zone=False) -> list[dict]` — fetches announcements across all enrolled (or specified) courses in a single `mod_forum_get_forums_by_courses` call plus batched `mod_forum_get_forum_discussions` calls, sorted newest-first by `post_time`.
- `get_site_news(client, *, forum_id=1, perpage=50, include_posts=True, filter_expired=True) -> list[dict]` — fetches site-wide news (default `forum_id=1`).

## Key Differences from EM3

- Replaces React Query hooks with synchronous read-only helpers on `MoodleClient`.
- Adds `extract_internal_links`, `reconstruct_threads`, `flatten_thread`, `timeend` expiry filtering, `get_course_announcements`, and `get_site_news`.
- Batches `mod_forum_get_discussion_posts` calls in one round trip via `call_many_safe`.

## Moodle 4.5 / NYCU E3 Edge Cases

- Every NYCU course has one `type=news` forum named `公告` (`forcesubscribe=1`); `perpage=50` covers typical term volumes (max ~27 observed).
- Forum read-tracking is disabled on E3 (`istracked=false`, `unreadpostscount=null`), so this SDK never calls mark-read endpoints.
- Site news uses `forumid=1` and contains posts with `timeend` display windows; expired posts are dropped when `filter_expired=True`.
- `mod_forum_get_discussion_posts` returns posts newest-first with the root post last; `reconstruct_threads` rebuilds chronological trees using `parentid`.
- Author names follow `系所 / 英文縮寫 姓名`; administrative units omit the abbreviation and are left intact by `clean_author` rather than risking truncating a person's name.
- Post HTML frequently links to internal E3 URLs (forums, discussions, folders, `dcpc_news`) which `extract_internal_links` surfaces structurally.
# Discussion pagination

Pass `all_pages=True` to `get_course_announcements`, `get_all_announcements`, or `get_site_news` to fetch every page. Set `filter_expired=False` to include expired discussions. The default preserves the single-page behavior.

Pagination for all forum discussions is shared by course and site announcement APIs.
