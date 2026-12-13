# Import all admin modules to ensure they are registered
# Regroup the admin sidebar into categories (see app_groups).
from lncrawler_api.admin import app_groups as app_groups
from lncrawler_api.admin import author_merge_admin as author_merge_admin
from lncrawler_api.admin import candidate_admin as candidate_admin
from lncrawler_api.admin import chapter_admin as chapter_admin
from lncrawler_api.admin import chat_admin as chat_admin
from lncrawler_api.admin import comment_admin as comment_admin
from lncrawler_api.admin import cover_admin as cover_admin
from lncrawler_api.admin import downloader_admin as downloader_admin
from lncrawler_api.admin import harvest_admin as harvest_admin
from lncrawler_api.admin import home as home
from lncrawler_api.admin import llm_admin as llm_admin
from lncrawler_api.admin import novel_admin as novel_admin
from lncrawler_api.admin import review_admin as review_admin
from lncrawler_api.admin import scheduler_admin as scheduler_admin
from lncrawler_api.admin import source_admin as source_admin
from lncrawler_api.admin import user_admin as user_admin
