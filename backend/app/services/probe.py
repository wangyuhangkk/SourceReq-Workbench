import ipaddress
import socket
import time

import httpx
import pymysql
import redis

BLOCKED = {"169.254.169.254", "metadata.google.internal"}


def _blocked(host: str) -> bool:
    if host in BLOCKED or host.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(socket.gethostbyname(host))
    except OSError:
        return False
    return ip.is_link_local or ip.is_multicast


def test_dependency(kind: str, host: str, port: str, username: str, password: str, database: str) -> tuple[str, str]:
    if not host or not port or str(host).startswith("${") or str(port).startswith("${"):
        return "信息不足", "缺少主机或端口"
    if _blocked(host):
        return "网络不可达", "目标地址不允许测试"
    try:
        port_num = int(port)
    except ValueError:
        return "信息不足", "端口不是数字"
    started = time.time()
    try:
        if kind == "mysql":
            if not username or not password or str(password).startswith("${"):
                return "信息不足", "缺少用户名或密码"
            conn = pymysql.connect(
                host=host, port=port_num, user=username, password=password,
                database=database or None, connect_timeout=5, read_timeout=5,
            )
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
            conn.close()
            return "成功", f"只读探测通过，耗时 {int((time.time() - started) * 1000)} ms"
        if kind == "redis":
            client = redis.Redis(host=host, port=port_num, password=password or None, socket_connect_timeout=5, socket_timeout=5)
            client.ping()
            return "成功", f"PING 成功，耗时 {int((time.time() - started) * 1000)} ms"
        with socket.create_connection((host, port_num), timeout=5):
            return "成功", f"端口可达，耗时 {int((time.time() - started) * 1000)} ms"
    except pymysql.err.OperationalError as exc:
        text = str(exc)
        if "Access denied" in text or "1045" in text:
            return "认证失败", "数据库拒绝了当前账号"
        if "timed out" in text.lower():
            return "超时", "连接超时"
        return "网络不可达", "无法建立数据库连接"
    except (socket.timeout, TimeoutError):
        return "超时", "连接超时"
    except Exception:
        return "网络不可达", "无法连通目标"


def has_placeholder(value: str) -> bool:
    return (not value) or "${" in value or "#{" in value or "{" in value or "待确认" in value


def test_external_api(method: str, url: str, confirmed: bool, second_confirm: bool) -> dict:
    method = (method or "GET").upper()
    if not confirmed:
        return {"ok": False, "status": "未确认", "detail": "测试前需要确认目标地址"}
    if has_placeholder(url):
        return {"ok": False, "status": "信息不足", "detail": "地址仍含未替换内容"}
    if method not in {"GET", "HEAD"} and not second_confirm:
        return {"ok": False, "status": "需要二次确认", "detail": "该调用可能改动外部数据"}
    host = url.split("/")[2] if "://" in url else ""
    if host and _blocked(host.split(":")[0]):
        return {"ok": False, "status": "拒绝", "detail": "目标地址不允许测试"}
    started = time.time()
    try:
        with httpx.Client(timeout=8, follow_redirects=False) as client:
            resp = client.request(method, url)
        summary = resp.text[:300].replace("\n", " ")
        return {
            "ok": True,
            "status": str(resp.status_code),
            "elapsed_ms": int((time.time() - started) * 1000),
            "detail": summary,
        }
    except httpx.TimeoutException:
        return {"ok": False, "status": "超时", "detail": "请求超时"}
    except Exception:
        return {"ok": False, "status": "失败", "detail": "请求未完成"}
