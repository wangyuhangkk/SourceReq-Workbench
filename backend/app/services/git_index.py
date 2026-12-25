import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    ExternalApi,
    FileIndex,
    GitRepo,
    Module,
    ModuleRelation,
    ProjectMemory,
    RuntimeDependency,
    Snapshot,
)
from app.security import decrypt_secret, encrypt_secret

SKIP_DIRS = {
    ".git", "node_modules", "dist", "build", "target", "out", ".idea", ".vscode",
    "vendor", "__pycache__", ".venv", "coverage", ".next",
}
SKIP_SUFFIX = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".jar", ".war",
    ".exe", ".dll", ".so", ".class", ".woff", ".woff2", ".ttf", ".mp4", ".lock",
}
SECRET_NAMES = {".env", "id_rsa", "id_dsa", "credentials.json", "secret.key"}
LANG = {
    ".java": "java", ".vue": "vue", ".js": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".sql": "sql", ".yml": "yaml", ".yaml": "yaml",
    ".xml": "xml", ".json": "json", ".properties": "properties", ".md": "markdown",
}


def _run_git(args: list[str], cwd: str | None = None, env: dict | None = None) -> str:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=merged,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "git 失败")[:800])
    return proc.stdout.strip()


def remove_tree(path: Path) -> None:
    if not path.exists():
        return

    def _clear_readonly(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    last_error = None
    for _ in range(5):
        try:
            shutil.rmtree(path, onerror=_clear_readonly)
            return
        except OSError as exc:
            last_error = exc
            time.sleep(0.4)
    if path.exists():
        raise RuntimeError(f"无法清理工作目录 {path}: {last_error}")


def clone_repo(repo: GitRepo, dest: Path) -> str:
    if dest.exists():
        remove_tree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    secret = decrypt_secret(repo.secret_enc)
    env = {"GIT_TERMINAL_PROMPT": "0"}
    url = repo.url
    if secret:
        # 凭证只进入本次进程请求头，不写入远程地址，也不经过 Windows 批处理脚本。
        username = repo.username or ("oauth2" if repo.auth_type == "token" else "")
        if repo.auth_type == "password" and not username:
            raise RuntimeError("用户名密码方式需要填写用户名")
        if username:
            basic = base64.b64encode(f"{username}:{secret}".encode("utf-8")).decode("ascii")
            header = f"Authorization: Basic {basic}"
        else:
            header = f"Authorization: Bearer {secret}"
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = header
    _run_git(["clone", "--depth", "50", url, str(dest)], env=env)
    sha = _run_git(["rev-parse", "HEAD"], cwd=str(dest))
    return sha


PAGE_FIRST = {".vue", ".html", ".htm", ".jsp", ".jsx", ".tsx"}
CODE_NEXT = {".java", ".js", ".ts", ".xml", ".yml", ".yaml", ".properties", ".sql", ".json"}


def file_rank(rel: str) -> tuple[int, str]:
    suffix = Path(rel).suffix.lower()
    if suffix in PAGE_FIRST:
        return (0, rel)
    if suffix in CODE_NEXT:
        return (1, rel)
    return (2, rel)


def iter_files(root: Path) -> tuple[list[tuple[str, Path]], bool]:
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if name in SECRET_NAMES or name.endswith(".pem") or name.endswith(".key"):
                continue
            if path.suffix.lower() in SKIP_SUFFIX:
                continue
            if path.stat().st_size > settings.max_file_bytes:
                continue
            found.append((rel, path))
    found.sort(key=lambda item: file_rank(item[0]))
    truncated = len(found) > settings.max_index_files
    return found[: settings.max_index_files], truncated


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="ignore")


def detect_modules(root: Path, files: list[tuple[str, Path]]) -> list[dict]:
    build_files = []
    for rel, path in files:
        name = Path(rel).name
        if name in {"pom.xml", "package.json", "build.gradle"}:
            build_files.append(rel)
    modules = []
    if build_files:
        for rel in build_files:
            parent = str(Path(rel).parent).replace("\\", "/")
            if parent == ".":
                parent = ""
            text = read_text(root / rel)
            # 只有聚合声明、没有业务源码的父工程不单独成模块。
            child_prefix = (parent + "/") if parent else ""
            has_code = any(
                f.startswith(child_prefix) and Path(f).suffix.lower() in {".java", ".vue", ".js", ".ts", ".sql"}
                for f, _ in files
            )
            is_aggregator = "<modules>" in text and not has_code
            if is_aggregator:
                continue
            modules.append({"name": Path(parent).name or root.name, "root_path": parent, "build": rel})
    if not modules:
        tops = sorted({rel.split("/")[0] for rel, _ in files if "/" in rel})
        for top in tops:
            if top in SKIP_DIRS:
                continue
            modules.append({"name": top, "root_path": top, "build": ""})
    if not modules:
        modules.append({"name": root.name, "root_path": "", "build": ""})
    return modules


def module_of(rel: str, modules: list[dict]) -> dict:
    best = modules[0]
    best_len = -1
    for mod in modules:
        root = mod["root_path"]
        if root == "" or rel == root or rel.startswith(root + "/"):
            if len(root) > best_len:
                best = mod
                best_len = len(root)
    return best


ENTRY_PATTERNS = [
    re.compile(r"@(RestController|Controller|RequestMapping|GetMapping|PostMapping)"),
    re.compile(r"(createRouter|path:\s*['\"]/)"),
    re.compile(r"@Scheduled"),
]
SQL_TABLE = re.compile(r"create\s+table\s+([`\"\[]?\w+)", re.I)
IMPORT_JAVA = re.compile(r"import\s+([\w\.]+);")


def analyze_file(rel: str, text: str) -> dict:
    entries = []
    for pat in ENTRY_PATTERNS:
        if pat.search(text):
            entries.append(rel)
            break
    tables = SQL_TABLE.findall(text)
    return {"entry": bool(entries), "tables": tables}


def heat_for_path(repo_dir: Path, root_path: str) -> int:
    args = ["log", "--since=90 days ago", "--pretty=format:", "--name-only"]
    if root_path:
        args.extend(["--", root_path])
    try:
        out = _run_git(args, cwd=str(repo_dir))
    except RuntimeError:
        return 0
    return len([line for line in out.splitlines() if line.strip()])


def parse_jdbc(text: str) -> dict:
    info = {"host": "", "port": "", "database": "", "username": "", "password": ""}
    m = re.search(r"jdbc:mysql://([^:/]+):?(\d+)?/([^\?\s]+)", text)
    if m:
        info["host"], info["port"], info["database"] = m.group(1), m.group(2) or "3306", m.group(3)
        window = text[m.start(): m.start() + 400]
        user = re.search(r"(?:username|user)\s*[:=]\s*['\"]?([^\s'\"]+)", window, re.I)
        pwd = re.search(r"password\s*[:=]\s*['\"]?([^\s'\"]+)", window, re.I)
        if user:
            info["username"] = user.group(1)
        if pwd:
            info["password"] = pwd.group(1)
    return info


def placeholder(value: str) -> bool:
    return (not value) or value.startswith("${") or value.startswith("#{") or "localhost" == value and False


def missing_fields(kind: str, info: dict) -> list[str]:
    missing = []
    for field in ("host", "port"):
        val = info.get(field) or ""
        if not val or str(val).startswith("${") or str(val).startswith("#{"):
            missing.append(field)
    if kind in {"mysql", "nacos"}:
        for field in ("username", "password"):
            val = info.get(field) or ""
            if not val or str(val).startswith("${"):
                missing.append(field)
    return missing


CONFIG_SUFFIXES = {".yml", ".yaml", ".properties", ".env"}
KIND_PURPOSE = {
    "mysql": "业务数据库",
    "redis": "缓存或会话",
    "nacos": "注册与配置中心",
    "elasticsearch": "检索服务",
    "sentinel": "流量治理控制台",
    "fastdfs": "文件存储",
    "logstash": "日志采集",
    "rabbitmq": "消息队列",
    "object-storage": "对象存储",
    "zookeeper": "协调服务",
    "kafka": "消息队列",
    "mongodb": "文档数据库",
}


def uncomment_config(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        if " #" in line:
            line = line.split(" #", 1)[0].rstrip()
        lines.append(line)
    return "\n".join(lines)


def empty_info() -> dict:
    return {"host": "", "port": "", "database": "", "username": "", "password": ""}


def split_host_port(value: str, default_port: str = "") -> tuple[str, str]:
    value = (value or "").strip().strip("'\"")
    if not value:
        return "", default_port
    if value.startswith("${") or value.startswith("#{"):
        return value, default_port
    if "://" in value:
        value = value.split("://", 1)[1]
    value = value.split("/", 1)[0]
    if value.count(":") == 1:
        host, port = value.split(":", 1)
        if port.isdigit() or port.startswith("${"):
            return host, port
    return value, default_port


def service_name(rel: str) -> str:
    parts = Path(rel).as_posix().split("/")
    if "src" in parts:
        idx = parts.index("src")
        if idx > 0:
            return parts[idx - 1]
    return parts[0] if parts else "unknown"


def file_profile(name: str, active: str) -> str:
    lower = name.lower()
    matched = re.match(r"application-([^.]+)\.(yml|yaml|properties)$", lower)
    if matched:
        return matched.group(1)
    if lower.startswith("bootstrap."):
        return active or "default"
    return "default"


def active_profile(texts: list[str]) -> str:
    for text in texts:
        matched = re.search(r"profiles:\s*\n\s*active:\s*['\"]?([\w-]+)", text)
        if matched:
            return matched.group(1)
        matched = re.search(r"spring\.profiles\.active\s*[:=]\s*['\"]?([\w-]+)", text)
        if matched:
            return matched.group(1)
    return ""


def block_after(text: str, key: str) -> str:
    matched = re.search(rf"(?im)^([ \t]*){re.escape(key)}\s*:\s*$", text)
    if not matched:
        return ""
    indent = len(matched.group(1).replace("\t", "    "))
    lines = []
    for line in text[matched.end():].splitlines():
        if not line.strip():
            lines.append(line)
            continue
        current = len(line) - len(line.lstrip(" \t"))
        if current <= indent:
            break
        lines.append(line)
    return "\n".join(lines)


def field_in(block: str, name: str) -> str:
    matched = re.search(rf"(?im)^\s*{re.escape(name)}\s*[:=]\s*['\"]?([^\s'\"]+)", block)
    return matched.group(1) if matched else ""


def parse_nacos_profiles(text: str) -> dict[str, dict]:
    server = block_after(block_after(text, "nacos"), "server") or block_after(text, "nacos")
    found = {}
    if not server:
        return found
    current = ""
    bucket = empty_info()
    for line in server.splitlines():
        profile = re.match(r"^(\s{2,4})([A-Za-z0-9_-]+):\s*$", line)
        if profile and profile.group(2) not in {"config", "discovery", "server"}:
            if current and (bucket["host"] or bucket["username"]):
                found[current] = bucket
            current = profile.group(2)
            bucket = empty_info()
            continue
        if not current:
            continue
        host = re.match(r"^\s+host:\s*['\"]?([^\s'\"]+)", line)
        user = re.match(r"^\s+username:\s*['\"]?([^\s'\"]+)", line)
        pwd = re.match(r"^\s+password:\s*['\"]?([^\s'\"]+)", line)
        addr = re.match(r"^\s+server-addr:\s*['\"]?([^\s'\"]+)", line)
        if host or addr:
            bucket["host"], bucket["port"] = split_host_port((host or addr).group(1), "8848")
        if user:
            bucket["username"] = user.group(1)
        if pwd:
            bucket["password"] = pwd.group(1)
    if current and (bucket["host"] or bucket["username"]):
        found[current] = bucket
    return found


def add_dep(found: list[dict], kind: str, service: str, profile: str, info: dict, evidence: str, required: bool = True) -> None:
    purpose = f"{service} · {profile} · {KIND_PURPOSE.get(kind, kind)}"
    found.append({
        "kind": kind,
        "purpose": purpose,
        "info": info,
        "evidence": evidence,
        "required": required,
        "extra": {"service": service, "profile": profile},
    })


def find_dependencies(files: list[tuple[str, Path]], root: Path) -> list[dict]:
    configs = []
    for rel, path in files:
        name = Path(rel).name.lower()
        runtime_config = (
            name.startswith("application")
            or name.startswith("bootstrap")
            or "compose" in name
            or name in {".env.example"}
        )
        if not runtime_config or path.suffix.lower() not in CONFIG_SUFFIXES | {""}:
            continue
        raw = read_text(path)
        configs.append((rel, name, uncomment_config(raw), raw))

    by_service: dict[str, list[tuple[str, str, str, str]]] = {}
    for item in configs:
        by_service.setdefault(service_name(item[0]), []).append(item)

    found: list[dict] = []
    for service, items in by_service.items():
        active = active_profile([text for _, _, text, _ in items])
        nacos_profiles: dict[str, dict] = {}
        for rel, name, text, _raw in items:
            nacos_profiles.update(parse_nacos_profiles(text))
        for rel, name, text, _raw in items:
            profile = file_profile(name, active)
            low = text.lower()
            if "jdbc:mysql://" in low:
                info = parse_jdbc(text)
                add_dep(found, "mysql", service, profile, info, rel)
            redis_block = block_after(text, "redis")
            if redis_block or re.search(r"(?im)^\s*redis:\s*$", text):
                info = empty_info()
                info["host"] = field_in(redis_block or text, "host")
                info["port"] = field_in(redis_block or text, "port") or "6379"
                info["database"] = field_in(redis_block or text, "database")
                info["password"] = field_in(redis_block or text, "password")
                add_dep(found, "redis", service, profile, info, rel)
            es_block = block_after(text, "elasticsearch")
            if es_block or "elasticsearch.host" in low:
                info = empty_info()
                info["host"] = field_in(es_block, "host") or field_in(text, "elasticsearch.host")
                info["port"] = field_in(es_block, "port") or field_in(text, "elasticsearch.port") or "9200"
                info["username"] = field_in(es_block, "username")
                info["password"] = field_in(es_block, "password")
                add_dep(found, "elasticsearch", service, profile, info, rel)
            if "nacos" in low:
                if nacos_profiles:
                    for nacos_profile, info in nacos_profiles.items():
                        add_dep(found, "nacos", service, nacos_profile, dict(info), rel)
                else:
                    info = empty_info()
                    addr = field_in(text, "server-addr")
                    info["host"], info["port"] = split_host_port(addr, "8848")
                    info["username"] = field_in(text, "username")
                    info["password"] = field_in(text, "password")
                    add_dep(found, "nacos", service, profile, info, rel)
            if "sentinel" in low:
                info = empty_info()
                dashboard = field_in(text, "dashboard")
                info["host"], info["port"] = split_host_port(dashboard, "")
                add_dep(found, "sentinel", service, profile, info, rel)
            fdfs_block = block_after(text, "fdfs") or block_after(text, "fastdfs")
            if fdfs_block or "tracker-list" in low:
                info = empty_info()
                tracker = re.search(r"tracker-list:\s*\n\s*-\s*([^\s]+)", fdfs_block or text)
                if tracker:
                    info["host"], info["port"] = split_host_port(tracker.group(1), "22122")
                add_dep(found, "fastdfs", service, profile, info, rel)
            logstash_block = block_after(text, "logstash")
            if logstash_block:
                info = empty_info()
                info["host"], info["port"] = split_host_port(field_in(logstash_block, "server-addr"), "")
                add_dep(found, "logstash", service, profile, info, rel, required=False)
            if "rabbitmq" in low or "amqp://" in low:
                info = empty_info()
                info["port"] = "5672"
                add_dep(found, "rabbitmq", service, profile, info, rel)
            if "minio" in low or ("oss" in low and "endpoint" in low):
                add_dep(found, "object-storage", service, profile, empty_info(), rel)
            if "zookeeper" in low and ("server-lists" in low or "zookeeper:" in low):
                info = empty_info()
                lists = field_in(text, "server-lists") or field_in(block_after(text, "zookeeper"), "server-lists")
                info["host"], info["port"] = split_host_port(lists.split(",")[0] if lists else "", "2181")
                add_dep(found, "zookeeper", service, profile, info, rel)
            if "kafka" in low and ("bootstrap-servers" in low or "bootstrap.servers" in low):
                info = empty_info()
                servers = field_in(text, "bootstrap-servers") or field_in(text, "bootstrap.servers")
                info["host"], info["port"] = split_host_port(servers.split(",")[0] if servers else "", "9092")
                add_dep(found, "kafka", service, profile, info, rel)
            if "mongodb" in low or "mongodb://" in low:
                info = empty_info()
                uri = re.search(r"mongodb://(?:[^@/\s]+@)?([^:/\s]+):?(\d+)?", text)
                if uri:
                    info["host"], info["port"] = uri.group(1), uri.group(2) or "27017"
                add_dep(found, "mongodb", service, profile, info, rel)

    uniq = {}
    for item in found:
        info = item["info"]
        key = (
            item["extra"]["service"],
            item["kind"],
            item["extra"]["profile"],
            info.get("host") or "",
            str(info.get("port") or ""),
            info.get("database") or "",
        )
        current = uniq.get(key)
        if not current:
            uniq[key] = item
            continue
        if item["info"].get("host") and not current["info"].get("host"):
            uniq[key] = item
    return list(uniq.values())


URL_RE = re.compile(r"https?://[^\s'\"\\)]+")
PROVIDER_RULES = [
    ("新点", "新点事项接口"),
    ("万行", "万行接口"),
    ("万达", "万达接口"),
    ("企业码", "企业码接口"),
    ("跨省通办", "跨省通办接口"),
    ("店小二", "店小二接口"),
    ("好差评", "好差评接口"),
    ("电子证照", "电子证照接口"),
    ("电子表单", "电子表单接口"),
    ("天气", "天气接口"),
    ("短信", "短信接口"),
    ("支付宝", "支付宝接口"),
    ("百家云", "百家云接口"),
    ("循道", "循道大模型接口"),
    ("智能问答", "智能问答接口"),
    ("智能评价", "智能评价接口"),
    ("材料智审", "材料智审接口"),
    ("研究院智审", "材料智审接口"),
    ("排队叫号", "排队叫号接口"),
    ("ems", "EMS快递接口"),
    ("一业一证", "一业一证接口"),
    ("百度", "百度接口"),
    ("用证", "用证接口"),
    ("证照", "用证接口"),
    ("情绪识别", "情绪识别接口"),
]
KEY_PROVIDERS = {
    "weather": "天气接口",
    "sms": "短信接口",
    "zfb": "支付宝接口",
    "baijiayun": "百家云接口",
    "xddmx": "循道大模型接口",
    "dzzz": "电子证照接口",
    "pbpj": "好差评接口",
    "smartevasystem": "智能评价接口",
    "smartask": "智能问答接口",
    "electronicform": "电子表单接口",
    "ems": "EMS快递接口",
    "queuesystem": "排队叫号接口",
    "yyyz": "一业一证接口",
    "yjyzsscan": "材料智审接口",
    "tasknumber": "万达接口",
    "cert": "用证接口",
}
INTERNAL_HINTS = (
    "服务发布地址",
    "内部调用服务",
    "inter服务",
    "interweb服务",
    "inter_web服务",
)
SKIP_URL_HINTS = (
    "localhost", "127.0.0.1", "schemas.", "www.w3.org", "maven.apache",
    "fastdf", "fastdfs", "/group1/",
)


def provider_from_text(text: str) -> str:
    low = text.lower()
    for keyword, label in PROVIDER_RULES:
        if keyword.lower() in low:
            return label
    return ""


def provider_from_url(url: str) -> str:
    low = url.lower()
    if "/api/zf/" in low or "code_apply" in low:
        return "万行接口"
    if "/syn/" in low or "/ac-queue/" in low or "/ac-dkb/" in low:
        return "万达接口"
    if "authlicencecode" in low:
        return "企业码接口"
    if "baijiayun" in low or "brtc-api" in low:
        return "百家云接口"
    if "clientgateway" in low:
        return "新点事项接口"
    if "/weather/" in low:
        return "天气接口"
    if "messagedata" in low or "smsservice" in low:
        return "短信接口"
    if "/alipay/" in low:
        return "支付宝接口"
    if "aip.baidubce.com" in low:
        return "百度接口"
    return ""


def clean_comment(line: str) -> str:
    text = line.strip()
    if text.startswith("#"):
        text = text[1:]
    elif text.startswith("//"):
        text = text[2:]
    elif "/*" in text:
        text = text.split("/*", 1)[1]
    return text.replace("*/", "").strip(" *")


def is_internal_api(url: str, context: str) -> bool:
    low_url = url.lower()
    low_ctx = context.lower()
    if any(hint in low_url for hint in SKIP_URL_HINTS):
        return True
    if "fastdfsnginxurl" in low_ctx or "fastdfs" in low_ctx:
        return True
    if any(hint in context for hint in INTERNAL_HINTS):
        return True
    if "/outer/" in low_url or "/web/inter" in low_url or "/web/baijiayun" in low_url:
        return True
    if "feign" in low_ctx and "http" not in low_url:
        return True
    return False


def endpoint_purpose(comment: str, key: str) -> str:
    text = comment or key or "外部接口"
    text = re.sub(r"https?://\S+", "", text).strip(" ：:-")
    return text[:255] or key or "外部接口"


def find_external_apis(files: list[tuple[str, Path]], root: Path) -> list[dict]:
    apis = []
    for rel, path in files:
        suffix = path.suffix.lower()
        name = Path(rel).name.lower()
        if suffix not in {".java", ".yml", ".yaml", ".properties"}:
            continue
        if suffix in {".yml", ".yaml", ".properties"} and not (
            name.startswith("application") or name.startswith("bootstrap")
        ):
            continue
        raw = read_text(path)
        lines = raw.splitlines()
        file_provider = provider_from_text(raw[:1500] + " " + Path(rel).name)
        section_provider = ""
        section_indent = -1
        key_stack: list[tuple[int, str]] = []
        recent_comment = ""
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                continue
            indent = len(line) - len(line.lstrip(" \t"))
            if stripped.startswith("#") or stripped.startswith("//") or stripped.startswith("*") or stripped.startswith("/*"):
                comment = clean_comment(stripped)
                recent_comment = comment or recent_comment
                found = provider_from_text(comment)
                if found:
                    section_provider = found
                    section_indent = indent
                continue
            uncommented = line.split(" #", 1)[0]
            key_match = re.match(r"\s*([A-Za-z0-9_.-]+)\s*[:=]", uncommented)
            key = key_match.group(1) if key_match else ""
            if suffix == ".java":
                java_key = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*\"https?://", uncommented)
                if java_key:
                    key = java_key.group(1)
            if key:
                while key_stack and key_stack[-1][0] >= indent:
                    key_stack.pop()
                key_stack.append((indent, key))
                if section_provider and indent < section_indent:
                    section_provider = ""
                    section_indent = -1
            inline = clean_comment(line.split(" #", 1)[1]) if " #" in line else ""
            urls = URL_RE.findall(uncommented)
            if not urls:
                recent_comment = ""
                continue
            parent_keys = " ".join(item[1] for item in key_stack)
            key_provider = ""
            for _, parent in reversed(key_stack):
                key_provider = KEY_PROVIDERS.get(parent.lower(), "")
                if key_provider:
                    break
            context = " ".join([recent_comment, inline, key, parent_keys, Path(rel).name])
            provider = (
                provider_from_text(inline)
                or provider_from_text(recent_comment)
                or key_provider
                or section_provider
                or provider_from_text(key)
            )
            if not provider and suffix == ".java":
                window = "\n".join(lines[max(0, idx - 12): idx + 1])
                provider = provider_from_text(window) or file_provider
            for url in urls:
                url = url.rstrip(".,;")
                if is_internal_api(url, context):
                    continue
                current_provider = provider or provider_from_url(url)
                if not current_provider:
                    if suffix == ".java":
                        continue
                    current_provider = "其他外部接口"
                method = "POST" if any(token in (inline + key).lower() for token in ("push", "submit", "save", "add", "post", "send")) else "GET"
                apis.append({
                    "name": current_provider,
                    "method": method,
                    "url": url,
                    "evidence": rel,
                    "feature": endpoint_purpose(inline or recent_comment, key),
                    "config_key": key,
                })
            recent_comment = ""
    uniq = {}
    for item in apis:
        key = (item["name"], item["url"], item["evidence"], item["feature"])
        uniq[key] = item
    return enrich_api_examples(list(uniq.values()), files)


SECRET_FIELD = re.compile(r"(token|secret|password|signature|accesstoken|appkey|apikey|appsecret|key)$", re.I)
PUT_RE = re.compile(r"""\.put\(\s*["']([^"']+)["']""")
GET_RE = re.compile(r"""\.get(?:String|Integer|JSONObject|JSONArray)?\(\s*["']([^"']+)["']""")
VO_RE = re.compile(r"(?:toBean|jsonToObject|parseObject)\([^,\n]+,\s*([A-Z][A-Za-z0-9_]+)\.class\)")
JSON_BLOCK_RE = re.compile(r"\{[^{}]{0,800}\}", re.S)


def mask_value(field: str, value):
    if SECRET_FIELD.search(field or ""):
        return "******"
    return value


def example_json(fields: list[str], literals: dict | None = None) -> str:
    return example_payload(fields, literals, {})


def clean_javadoc(block: str) -> list[str]:
    lines = []
    for line in block.splitlines():
        line = re.sub(r"^\s*\*\s?", "", line).strip()
        if line and not line.startswith("@"):
            lines.append(line)
    return lines


def sample_from_desc(desc: str) -> str:
    match = re.search(r"示例值[:：]\s*([^\s，。；;]+)", desc or "")
    if match:
        return match.group(1)
    match = re.search(r"数值[:：]\s*([0-9A-Za-z]+)", desc or "")
    if match:
        return match.group(1)
    return ""


def parse_field_docs(text: str) -> dict[str, dict]:
    docs: dict[str, dict] = {}
    for match in re.finditer(r"/\*\*((?:(?!\*/).)*)\*/\s*(?:@[^\n]+\s*)*private\s+[\w.<>,\s]+\s+(\w+)\s*;", text, re.S):
        lines = clean_javadoc(match.group(1))
        sample = ""
        desc_lines = []
        take_sample = False
        for line in lines:
            if line.startswith("示例值"):
                rest = re.sub(r"^示例值[:：]?\s*", "", line).strip()
                if rest:
                    sample = rest
                    take_sample = False
                else:
                    take_sample = True
                continue
            if take_sample:
                sample = line
                take_sample = False
                continue
            desc_lines.append(line)
        desc = "；".join(desc_lines)
        if "MyBatis Generator" in desc or "database column" in desc:
            desc = ""
        docs[match.group(2)] = {"desc": desc, "sample": sample or sample_from_desc(desc)}
    for field, desc in re.findall(r'@param\s+"([^"]+)"\s*:\s*"([^"]+)"', text):
        docs.setdefault(field, {"desc": desc, "sample": sample_from_desc(desc)})
    cleaned = strip_java_comments(text)
    for field in re.findall(r"private\s+[\w.<>,\s]+\s+(\w+)\s*;", cleaned):
        docs.setdefault(field, {"desc": "", "sample": ""})
    return docs


def pick_field_docs(fields: list[str], docs_list: list[dict[str, dict]]) -> dict[str, dict]:
    fieldset = set(fields)
    ranked = sorted(docs_list, key=lambda item: len(fieldset & set(item)), reverse=True)
    picked = {}
    best = ranked[0] if ranked and fieldset & set(ranked[0]) else {}
    generic = {"code", "message", "data", "status", "type", "name", "url", "method", "id", "msg", "result"}
    for field in fields:
        if field in best and (best[field].get("desc") or best[field].get("sample")):
            picked[field] = best[field]
            continue
        if field in generic:
            continue
        owners = [docs[field] for docs in docs_list if field in docs and docs[field].get("desc")]
        uniq = {item.get("desc") for item in owners}
        if len(uniq) == 1:
            picked[field] = owners[0]
    return picked


def literal_value(raw: str):
    if raw in {"true", "false"}:
        return raw == "true"
    if re.fullmatch(r"-?\d+", raw or ""):
        return int(raw)
    return raw


def strip_java_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//.*", "", text)


def extract_literals(window: str) -> dict:
    window = strip_java_comments(window)
    found = {}
    for field, double, single, number in re.findall(
        r"""\.put\(\s*["']([^"']+)["']\s*,\s*(?:"([^"]*)"|'([^']*)'|(-?\d+)|true|false)""",
        window,
    ):
        found[field] = double or single or number
    for name, double, number in re.findall(
        r"""\.set([A-Z][A-Za-z0-9_]*)\(\s*(?:"([^"]*)"|(-?\d+))\s*\)""",
        window,
    ):
        found[name[0].lower() + name[1:]] = double or number
    return {key: literal_value(value) if isinstance(value, str) else value for key, value in found.items()}


def example_payload(fields: list[str], literals: dict | None = None, docs: dict | None = None) -> str:
    if not fields and not literals:
        return "待确认"
    lines = ["{"]
    seen = set()
    items = []
    for field in fields:
        if field in seen or field in {"json"}:
            continue
        seen.add(field)
        desc = ((docs or {}).get(field) or {}).get("desc") or "待确认"
        desc = re.sub(r"\s+", " ", desc).strip() or "待确认"
        items.append(f'  "{field}": {desc}')
    if not items:
        return "待确认"
    lines.append(",\n".join(items))
    lines.append("}")
    return "\n".join(lines)


def vo_fields(files: list[tuple[str, Path]], class_name: str) -> list[str]:
    for rel, path in files:
        if path.name == f"{class_name}.java":
            text = read_text(path)
            return re.findall(r"private\s+[\w.<>,\s]+\s+(\w+)\s*;", text)
    return []


METHOD_START_RE = re.compile(
    r"(?:public|private|protected)\s+[\w.<>,\[\]\s]+\s+\w+\s*\([^;{}]*\)\s*(?:throws[^{]*)?\{"
)
CALL_MARKS = ("sendPost", "httpPost", "httpGet", "doPost", "doGet", "exchange(", "ClientServer.send", ".send(")
SET_RE = re.compile(r"\.set([A-Z][A-Za-z0-9_]*)\(")
JSON_VO_RE = re.compile(r"toJSONString\(\s*(\w+)\s*\)")
NEW_VO_RE = re.compile(r"([A-Z][A-Za-z0-9_]*(?:Vo|Data|VO))\s+(\w+)\s*=\s*new\s+\1")
PARAM_TYPE_RE = re.compile(r"([A-Z][A-Za-z0-9_]*)\s+(\w+)")
BEAN_MAP_RE = re.compile(r"beanToMap\(\s*(\w+)\s*\)")
HTTP_ARG_RE = re.compile(
    r"(?:sendPost\w*|httpPost\w*|httpGet\w*|doPost|doGet|exchange|ClientServer\.send|\.send)\s*\(\s*([A-Za-z_][A-Za-z0-9_]*|\"https?://[^\"]+\")",
    re.S,
)


def method_invokes_api(method: str, needles: list[str]) -> bool:
    args = [item.strip('"') for item in HTTP_ARG_RE.findall(method)]
    for needle in needles:
        if needle in args:
            return True
        if (needle.startswith("http") or needle.startswith("/")) and needle in method and any(mark in method for mark in CALL_MARKS):
            return True
    return False


def setter_fields(window: str) -> list[str]:
    fields = []
    for name in SET_RE.findall(window):
        fields.append(name[0].lower() + name[1:])
    return fields


def iter_java_methods(text: str) -> list[str]:
    matches = list(METHOD_START_RE.finditer(text))
    methods = []
    for idx, match in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        methods.append(text[match.start():end])
    return methods


def nearby_java_window(text: str, needle: str) -> str:
    best = ""
    best_score = -1
    start = 0
    while True:
        idx = text.find(needle, start)
        if idx < 0:
            break
        window = text[max(0, idx - 1200): idx + 1800]
        score = window.count(".put(") + window.count("sendPost") + window.count("httpPost") + window.count(".get(")
        if score > best_score:
            best = window
            best_score = score
        start = idx + len(needle)
    return best


def api_needles(api: dict, shared_url: bool) -> list[str]:
    url = api.get("url") or ""
    key = api.get("config_key") or ""
    path = ""
    if "://" in url:
        parsed = url.split("://", 1)[1]
        path = "/" + parsed.split("/", 1)[1] if "/" in parsed else ""
        path = path.split("?", 1)[0]
    needles = []
    if key and key not in GENERIC_KEYS and len(key) >= 4:
        needles.append(key)
        if not key.endswith("Url"):
            needles.append(key + "Url")
    if path and len(path) >= 8 and not shared_url:
        needles.append(path)
    if url and not shared_url:
        needles.append(url)
    return needles


def mask_sample(value):
    if isinstance(value, dict):
        return {key: mask_value(key, mask_sample(item)) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_sample(item) for item in value[:3]]
    return value


def extract_commented_json(window: str) -> dict:
    joined = re.sub(r'"\s*\+\s*"', "", window)
    candidates = []
    for raw in re.findall(r'(?:result|json)\s*=\s*"((?:\\.|[^"\\])*)"', joined):
        candidates.append(raw.replace('\\"', '"').replace("\\n", "").replace("\n", ""))
    unescaped = joined.replace('\\"', '"')
    candidates.extend(JSON_BLOCK_RE.findall(unescaped))
    for block in candidates:
        if '"code"' not in block and '"message"' not in block and '"data"' not in block:
            continue
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            start = block.find("{")
            end = block.rfind("}")
            if start < 0 or end <= start:
                continue
            try:
                data = json.loads(block[start:end + 1])
            except json.JSONDecodeError:
                continue
        if isinstance(data, dict):
            return mask_sample(data)
    return {}


GENERIC_KEYS = {"url", "host", "port", "uri", "path", "baseurl", "newurl", "baseURL"}


def request_vo_fields(window: str, vo_index: dict[str, list[str]]) -> list[str]:
    fields = []
    signature = re.sub(r"@[A-Za-z0-9_]+(?:\([^)]*\))?", " ", window.split("{", 1)[0])
    var_types = {var: cls for cls, var in PARAM_TYPE_RE.findall(signature)}
    var_types.update({var: cls for cls, var in NEW_VO_RE.findall(window)})
    for var in JSON_VO_RE.findall(window) + BEAN_MAP_RE.findall(window):
        class_name = var_types.get(var, "")
        if class_name and not class_name.startswith("Response"):
            fields.extend(vo_index.get(class_name, []))
    if fields:
        return fields
    for class_name, _var in NEW_VO_RE.findall(window):
        if class_name.startswith("Response"):
            continue
        if class_name.endswith(("ApplyVo", "RequestVo", "PushVo", "InfoVo", "KeyVo", "OneKeyVo", "RequestData")):
            fields.extend(vo_index.get(class_name, []))
    return fields


def collect_call_evidence(api: dict, java_files: list[tuple[str, str]], vo_index: dict[str, list[str]], shared_url: bool) -> tuple[list[str], list[str], dict, dict, str]:
    url = api.get("url") or ""
    key = api.get("config_key") or ""
    query_fields = []
    if "?" in url:
        query = url.split("?", 1)[1]
        query_fields = [part.split("=", 1)[0] for part in query.split("&") if part]
    needles = api_needles(api, shared_url)
    request_fields: list[str] = list(query_fields)
    response_fields: list[str] = []
    request_literals: dict = {}
    response_literals: dict = {}
    evidence = api.get("evidence") or ""
    windows = []
    builder_windows = []
    for rel, text in java_files:
        methods = iter_java_methods(text)
        matched = False
        for method in methods:
            if not needles:
                continue
            if method_invokes_api(method, needles):
                windows.append(method)
                evidence = rel
                matched = True
            elif key and key in method:
                builder_windows.append(method)
        if not matched and not shared_url and api.get("evidence", "").endswith(".java") and rel == api["evidence"] and url in text:
            window = nearby_java_window(text, url)
            if window:
                windows.append(window)
    if not windows:
        for rel, text in java_files:
            hit = next((needle for needle in needles if needle in text), "")
            if not hit and not shared_url and url and url in text:
                hit = url
            if not hit:
                continue
            window = nearby_java_window(text, hit)
            if window:
                windows.append(window)
                evidence = rel
    for window in windows:
        split_at = min((window.find(mark) for mark in CALL_MARKS if mark in window), default=-1)
        before = window if split_at < 0 else window[:split_at]
        after = window if split_at < 0 else window[split_at:]
        before_code = strip_java_comments(before)
        request_fields.extend(PUT_RE.findall(before_code))
        if split_at >= 0:
            request_fields.extend(setter_fields(before_code))
        request_fields.extend(request_vo_fields(before_code, vo_index))
        request_literals.update(extract_literals(before))
        response_fields.extend(GET_RE.findall(after))
        sample = extract_commented_json(after or window)
        if sample:
            response_literals.update(sample)
            response_fields.extend(sample.keys())
        for class_name in VO_RE.findall(after or window):
            response_fields.extend(vo_index.get(class_name, []))
    if not [field for field in request_fields if field not in query_fields]:
        for window in builder_windows:
            request_fields.extend(request_vo_fields(window, vo_index))
            for key, value in extract_literals(window).items():
                if key in request_fields:
                    request_literals[key] = value
    request_fields = [field for field in request_fields if field not in {"json"}]
    response_fields = [field for field in response_fields if field not in {"json"}]
    return request_fields, response_fields, request_literals, response_literals, evidence


def enrich_api_examples(apis: list[dict], files: list[tuple[str, Path]]) -> list[dict]:
    java_files = []
    vo_index = {}
    docs_list = []
    url_counts: dict[str, int] = {}
    for api in apis:
        url = api.get("url") or ""
        url_counts[url] = url_counts.get(url, 0) + 1
    for rel, path in files:
        if path.suffix.lower() != ".java":
            continue
        text = read_text(path)
        java_files.append((rel, text))
        docs = parse_field_docs(text)
        if docs:
            docs_list.append(docs)
        cleaned = strip_java_comments(text)
        fields = re.findall(r"private\s+[\w.<>,\s]+\s+(\w+)\s*;", cleaned)
        if fields:
            vo_index[path.stem] = fields
    for api in apis:
        shared_url = url_counts.get(api.get("url") or "", 0) > 1
        request_fields, response_fields, request_literals, response_literals, call_evidence = collect_call_evidence(
            api, java_files, vo_index, shared_url
        )
        request_docs = pick_field_docs(request_fields, docs_list)
        response_docs = pick_field_docs(response_fields, docs_list)
        for field in request_fields:
            if field not in request_docs and field in response_docs:
                request_docs[field] = response_docs[field]
        api["request_example"] = example_payload(request_fields, request_literals, request_docs)
        api["response_example"] = example_payload(response_fields, response_literals, response_docs)
        if call_evidence and call_evidence != api.get("evidence"):
            api["call_evidence"] = call_evidence
        if api["request_example"] != "待确认" or api["response_example"] != "待确认":
            api["precondition"] = "调用前需确认地址、认证和网络可达；示例字段来自源码调用处"
        else:
            api["precondition"] = "调用前需确认地址、认证和网络可达；源码中未解析到入参或出参示例"
    return apis


def simple_embed(text: str) -> list[float]:
    vec = [0.0] * 32
    for token in re.findall(r"[\w\u4e00-\u9fff]{2,}", text.lower()):
        vec[hash(token) % 32] += 1.0
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [v / norm for v in vec]


def index_repo(db: Session, repo: GitRepo, job_step) -> Snapshot:
    work = Path(settings.work_dir) / f"repo-{repo.id}"
    job_step("克隆仓库")
    sha = clone_repo(repo, work)
    try:
        job_step("扫描文件")
        files, truncated = iter_files(work)
        snap_dir = Path(settings.snapshot_dir) / f"repo-{repo.id}-{sha[:10]}"
        if snap_dir.exists():
            shutil.rmtree(snap_dir, ignore_errors=True)
        snap_dir.mkdir(parents=True, exist_ok=True)
        snapshot = Snapshot(repo_id=repo.id, project_id=repo.project_id, commit_sha=sha, file_count=len(files))
        db.add(snapshot)
        db.flush()
        contents = {}
        for rel, path in files:
            text = read_text(path)
            contents[rel] = text
            target = snap_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            db.add(FileIndex(
                snapshot_id=snapshot.id,
                path=rel,
                language=LANG.get(path.suffix.lower(), "other"),
                content_hash=hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest(),
                size=len(text.encode("utf-8", errors="ignore")),
            ))
        job_step("划分模块")
        detected = detect_modules(work, files)
        for mod in detected:
            if not mod["root_path"]:
                mod["name"] = repo.name
        module_rows = []
        stats = {m["root_path"]: {"entry": 0, "files": []} for m in detected}
        for rel, text in contents.items():
            mod = module_of(rel, detected)
            info = analyze_file(rel, text)
            if info["entry"]:
                stats[mod["root_path"]]["entry"] += 1
            stats[mod["root_path"]]["files"].append(rel)
        # 保留人工锁定的旧模块字段
        old_modules = db.query(Module).filter(Module.repo_id == repo.id, Module.ignored.is_(False)).all()
        locked = {}
        for old in old_modules:
            fields = json.loads(old.locked_fields or "[]")
            if fields:
                locked[old.root_path] = old
        for mod in detected:
            root_path = mod["root_path"]
            evidence = stats[root_path]["files"][:8]
            responsibility = f"{mod['name']} 包含 {len(stats[root_path]['files'])} 个已索引文件。"
            if evidence:
                responsibility += " 代表文件：" + "、".join(evidence[:3])
            category = "一般"
            if stats[root_path]["entry"] >= 1:
                category = "重要"
            if stats[root_path]["entry"] >= 2:
                category = "核心"
            row = Module(
                project_id=repo.project_id,
                snapshot_id=snapshot.id,
                repo_id=repo.id,
                name=mod["name"],
                root_path=root_path,
                responsibility=responsibility,
                evidence_paths=json.dumps(evidence, ensure_ascii=False),
                category=category,
                heat_90d=heat_for_path(work, root_path),
                entry_count=stats[root_path]["entry"],
            )
            prev = locked.get(root_path)
            if prev:
                fields = json.loads(prev.locked_fields or "[]")
                for field in fields:
                    if hasattr(row, field):
                        setattr(row, field, getattr(prev, field))
                row.locked_fields = prev.locked_fields
                row.focus = prev.focus
                row.manage_note = prev.manage_note
            db.add(row)
            db.flush()
            module_rows.append(row)
        # 依赖：按 import 包名是否落在其他模块路径上粗算
        by_root = {m.root_path: m for m in module_rows}
        fan = {m.id: 0 for m in module_rows}
        for rel, text in contents.items():
            if not rel.endswith(".java"):
                continue
            src = module_of(rel, detected)
            src_row = by_root.get(src["root_path"])
            for imp in IMPORT_JAVA.findall(text):
                for other in module_rows:
                    token = other.name.replace("-", "")
                    if other.id != src_row.id and token and token.lower() in imp.lower():
                        db.add(ModuleRelation(snapshot_id=snapshot.id, from_module_id=src_row.id, to_module_id=other.id))
                        fan[other.id] += 1
        for row in module_rows:
            row.fan_in = fan[row.id]
            if row.fan_in >= 2 and "category" not in json.loads(row.locked_fields or "[]"):
                row.category = "核心"
        job_step("识别依赖与接口")
        for dep in find_dependencies(files, work):
            info = dep["info"]
            db.add(RuntimeDependency(
                project_id=repo.project_id,
                snapshot_id=snapshot.id,
                repo_id=repo.id,
                kind=dep["kind"],
                purpose=dep["purpose"],
                required=dep.get("required", True),
                host=info.get("host") or "",
                port=str(info.get("port") or ""),
                database=info.get("database") or "",
                username=info.get("username") or "",
                password_enc=encrypt_secret(info.get("password") or ""),
                extra=json.dumps(dep.get("extra") or {}, ensure_ascii=False),
                missing=json.dumps(missing_fields(dep["kind"], info), ensure_ascii=False),
                evidence_path=dep["evidence"],
            ))
        for api in find_external_apis(files, work):
            complete = bool(api["url"]) and "${" not in api["url"] and "{" not in api["url"]
            db.add(ExternalApi(
                project_id=repo.project_id,
                snapshot_id=snapshot.id,
                repo_id=repo.id,
                name=api["name"][:128],
                method=api["method"],
                url=api["url"],
                request_example=api.get("request_example") or "待确认",
                response_example=api.get("response_example") or "待确认",
                precondition=api.get("precondition") or "调用前需确认地址、认证和网络可达",
                core_feature=api["feature"],
                evidence_path=api["evidence"],
                example_complete=complete,
            ))
        job_step("生成项目记忆")
        for row in module_rows:
            content = row.responsibility
            db.add(ProjectMemory(
                project_id=repo.project_id,
                snapshot_id=snapshot.id,
                kind="module",
                title=row.name,
                content=content,
                evidence_path=(json.loads(row.evidence_paths) or [""])[0],
                embedding=json.dumps(simple_embed(row.name + content)),
            ))
        for rel, text in contents.items():
            if analyze_file(rel, text)["entry"]:
                db.add(ProjectMemory(
                    project_id=repo.project_id,
                    snapshot_id=snapshot.id,
                    kind="entry",
                    title=Path(rel).name,
                    content=text[:400],
                    evidence_path=rel,
                    embedding=json.dumps(simple_embed(rel + text[:200])),
                ))
        repo.last_snapshot_id = snapshot.id
        repo.last_status = "已索引"
        repo.last_error = (
            f"索引达到上限 {settings.max_index_files}，已优先保留页面和源码，其余文件未纳入"
            if truncated else ""
        )
        db.commit()
        return snapshot
    finally:
        try:
            remove_tree(work)
        except Exception:
            pass


def snapshot_file(snapshot_id: int, rel: str) -> str:
    # 快照目录按仓库和提交保存，读取时由调用方传入已定位目录。
    return rel
