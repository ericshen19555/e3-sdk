# Archive paths

`build_archive_path(course) -> str` formats the default archive directory using course metadata. The archive layer owns this layout and can evolve independently of Moodle API wrappers.

The SDK's existing `ParsedCourse.archive_path` and `build_course_archive_path` remain available for compatibility. Tests compare the default layouts.
