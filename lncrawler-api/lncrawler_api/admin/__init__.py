# Import all admin modules to ensure they are registered
# Regroup the admin sidebar into categories (see app_groups).
from . import app_groups as app_groups
from . import author_merge_admin as author_merge_admin
from . import candidate_admin as candidate_admin
from . import chapter_admin as chapter_admin
from . import chat_admin as chat_admin
from . import comment_admin as comment_admin
from . import cover_admin as cover_admin
from . import downloader_admin as downloader_admin
from . import harvest_admin as harvest_admin
from . import home as home
from . import llm_admin as llm_admin
from . import novel_admin as novel_admin
from . import review_admin as review_admin
from . import scheduler_admin as scheduler_admin
from . import source_admin as source_admin
from . import user_admin as user_admin
