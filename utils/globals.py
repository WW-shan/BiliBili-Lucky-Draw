import os
import random

from dotenv import load_dotenv

from utils.ip_util import get_host_ip

# 加载 .env 文件
load_dotenv()
# 读取变量
max_checks = int(os.getenv("max_checks"))
home_url = os.getenv("home_url")
my_user_id = os.getenv("my_user_id")
ignore_link = os.getenv("ignore_link")
multi_users = os.getenv("multi_users")
do_type = os.getenv("do_type")
is_remove = os.getenv("is_remove")
remove_cnt = os.getenv("remove_cnt")
cookie_value = os.getenv("cookie_value")
# 读取变量
dbname = os.getenv("MYSQL_DATABASE")
user = os.getenv("MYSQL_USER")
passwd = os.getenv("MYSQL_PASSWORD")
root_passwd = os.getenv("MYSQL_ROOT_PASSWORD")
port = int(os.getenv("PORT"))
charset = 'utf8mb4'

notify_switch = os.getenv("notify_switch")
FangTang_KEY = os.getenv("FangTang_KEY")
DRIVER_VERSION = os.getenv("DRIVER_VERSION")


def getHost():
    host = get_infos("DB_HOST")
    if len(host) != 0:
        return host
    return get_host_ip()


def get_infos(str):
    users = os.getenv(str)
    return users


def get_random_comment_content():
    comments = get_multi_infos("comment_content")
    return get_random_from_list(comments)


def get_random_share_content():
    shares = get_multi_infos("share_content")
    return get_random_from_list(shares)


def get_multi_infos(str):
    users = os.getenv(str)
    if len(users) != 0:
        return users.split('|')
    return {}


def get_random_from_list(list):
    if len(list) != 0:
        return random.choice(list)
    return "_"


share_content = get_random_share_content()
comment_content = get_random_comment_content()
ups = get_multi_infos("ups")
db_host = getHost()
selenium_url = os.getenv("SELENIUM_URL") or "http://" + getHost() + ":5555"
selenium_page_load_timeout = int(os.getenv("SELENIUM_PAGE_LOAD_TIMEOUT", "45"))
selenium_script_timeout = int(os.getenv("SELENIUM_SCRIPT_TIMEOUT", "90"))
schedule_interval_hours = max(1, int(os.getenv("SCHEDULE_INTERVAL_HOURS", "3")))
discovery_interval_hours = max(
    1,
    int(os.getenv("DISCOVERY_INTERVAL_HOURS", str(schedule_interval_hours))),
)
discovery_interval_minutes = max(
    1,
    int(os.getenv(
        "DISCOVERY_INTERVAL_MINUTES",
        str(discovery_interval_hours * 60),
    )),
)
action_interval_minutes = max(1, int(os.getenv("ACTION_INTERVAL_MINUTES", "5")))
verification_cooldown_minutes = max(
    1,
    int(os.getenv("BILIBILI_VERIFICATION_COOLDOWN_MINUTES", "30")),
)
verify_batch_limit = max(1, int(os.getenv("VERIFY_BATCH_LIMIT", "20")))
auto_run_on_start = os.getenv("AUTO_RUN_ON_START", "true").strip().lower() in ("1", "true", "yes", "y")
share_batch_limit = max(1, int(os.getenv("SHARE_BATCH_LIMIT", "20")))
idle_poll_seconds = max(1, int(os.getenv("IDLE_POLL_SECONDS", "30")))
detail_request_min_seconds = max(
    0, int(os.getenv("DETAIL_REQUEST_MIN_SECONDS", "3"))
)
detail_request_max_seconds = max(
    detail_request_min_seconds,
    int(os.getenv("DETAIL_REQUEST_MAX_SECONDS", "6")),
)
tobili_catalog_enabled = os.getenv(
    "TOBILI_CATALOG_ENABLED", "true"
).strip().lower() in ("1", "true", "yes", "y")
topic_ids = tuple(
    item.strip()
    for item in os.getenv("TOPIC_IDS", "12031").split(",")
    if item.strip().isdigit()
)
# Read-only verification traffic can use a separate egress.  Login and social
# actions deliberately keep using the direct VPS egress.
verification_proxy_url = os.getenv("VERIFICATION_PROXY_URL", "").strip()

if __name__ == '__main__':
    print(db_host)
    print(selenium_url)
