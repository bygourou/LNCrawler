# Import all admin modules to ensure they are registered
# Regroup the admin sidebar into categories (see app_groups).
from . import (
    app_groups,  # noqa: F401
    author_merge_admin,
    candidate_admin,
    chapter_admin,
    chat_admin,
    comment_admin,
    cover_admin,
    downloader_admin,
    harvest_admin,
    home,
    llm_admin,
    novel_admin,
    review_admin,
    scheduler_admin,
    source_admin,
    user_admin,
)
