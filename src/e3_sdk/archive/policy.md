# Archive course selection

`select_courses(courses, include_ids=None, exclude_ids=())` filters enrolled course dictionaries in their original order. An absent allowlist selects all courses. An empty allowlist selects none. Exclusions take precedence.

Selection affects future synchronization only. Existing files and Git history remain unchanged.

Repository-local exclusions are loaded by the runner from `e3-archive-policy.toml` in the Git directory and take precedence over all run options.
