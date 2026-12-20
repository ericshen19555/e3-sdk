# Archive course selection

`select_courses(courses, include_ids=None, exclude_ids=())` filters enrolled course dictionaries in their original order. An absent allowlist selects all courses. An empty allowlist selects none. Exclusions take precedence.

Selection affects future synchronization only. Existing files and Git history remain unchanged.
