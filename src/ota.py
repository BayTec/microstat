import asyncio
import binascii
import hashlib
import json
import logger
import os
import socket

OTA_STAGING_DIR = "ota_staging"
OTA_BACKUP_DIR = "ota_backup"
OTA_PENDING_FILE = "files/ota_pending.json"
PROTECTED_EXACT = ("config.py", "boot.py")
PROTECTED_PREFIXES = ("files/", "ota_staging/", "ota_backup/")
HTTP_TIMEOUT_S = 15
CHUNK_SIZE = 1024


def _file_exists(path: str) -> bool:
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _ensure_dirs(path: str) -> None:
    parts = path.split("/")[:-1]
    curr = ""
    for part in parts:
        if not part:
            continue
        curr = part if not curr else f"{curr}/{part}"
        if not _file_exists(curr):
            os.mkdir(curr)


def _rmtree(path: str) -> None:
    if not _file_exists(path):
        return
    try:
        entries = os.listdir(path)
    except OSError:
        try:
            os.remove(path)
        except OSError:
            pass
        return

    for name in entries:
        child = f"{path}/{name}"
        _rmtree(child)
    try:
        os.rmdir(path)
    except OSError:
        pass


def is_safe_ota_path(rel_path: str) -> bool:
    if not isinstance(rel_path, str) or not rel_path:
        return False
    if rel_path.startswith("/") or "\\" in rel_path:
        return False
    parts = rel_path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if rel_path in PROTECTED_EXACT:
        return False
    for prefix in PROTECTED_PREFIXES:
        if rel_path.startswith(prefix):
            return False
    return True


def _parse_url(url: str) -> tuple[bool, str, int, str]:
    if url.startswith("https://"):
        use_ssl = True
        rest = url[8:]
        default_port = 443
    elif url.startswith("http://"):
        use_ssl = False
        rest = url[7:]
        default_port = 80
    else:
        raise ValueError(f"Unsupported URL scheme: {url}")

    if "/" in rest:
        host_port, path = rest.split("/", 1)
        path = "/" + path
    else:
        host_port, path = rest, "/"

    if ":" in host_port:
        host, port_str = host_port.rsplit(":", 1)
        port = int(port_str)
    else:
        host, port = host_port, default_port

    if not host:
        raise ValueError(f"Missing host in URL: {url}")
    return use_ssl, host, port, path


def _resolve_file_url(manifest_url: str, base_url: str | None, rel_path: str) -> str:
    if base_url:
        base = base_url.rstrip("/")
        return f"{base}/{rel_path}"
    parent = manifest_url.rsplit("/", 1)[0]
    return f"{parent}/{rel_path}"


def _open_http_socket(url: str):
    use_ssl, host, port, path = _parse_url(url)
    addr = socket.getaddrinfo(host, port)[0][-1]
    sock = socket.socket()
    sock.settimeout(HTTP_TIMEOUT_S)
    sock.connect(addr)
    if use_ssl:
        import ssl

        sock = ssl.wrap_socket(sock, server_hostname=host)

    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        f"Accept-Encoding: identity\r\n"
        f"Connection: close\r\n\r\n"
    ).encode()
    sock.sendall(req)
    return sock


def _read_http_headers(sock) -> tuple[int, dict, bytes]:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(512)
        if not chunk:
            raise OSError("Unexpected EOF reading HTTP headers")
        buf += chunk
        if len(buf) > 8192:
            raise ValueError("HTTP headers too large")

    header_bytes, leftover = buf.split(b"\r\n\r\n", 1)
    lines = header_bytes.decode().split("\r\n")
    status_parts = lines[0].split(" ", 2)
    if len(status_parts) < 2:
        raise ValueError(f"Malformed HTTP status line: {lines[0]}")
    status_code = int(status_parts[1])

    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, leftover


async def _stream_to_file(
    url: str, dest_path: str | None = None
) -> tuple[bytes | None, int, str]:
    """Download URL, optionally streaming to `dest_path`.

    Returns (memory_bytes_or_none, total_size, sha256_hex).
    """
    sock = _open_http_socket(url)
    try:
        status_code, headers, leftover = _read_http_headers(sock)
        if status_code != 200:
            raise OSError(f"HTTP {status_code} for {url}")

        chunked = "chunked" in headers.get("transfer-encoding", "").lower()
        content_len_str = headers.get("content-length")
        content_len = int(content_len_str) if content_len_str is not None else None

        sha = hashlib.sha256()
        total = 0
        mem_parts = [] if dest_path is None else None
        out_file = None
        if dest_path is not None:
            _ensure_dirs(dest_path)
            out_file = open(dest_path, "wb")

        try:
            def write_chunk(data: bytes) -> None:
                nonlocal total
                if not data:
                    return
                sha.update(data)
                total += len(data)
                if out_file is not None:
                    out_file.write(data)
                elif mem_parts is not None:
                    mem_parts.append(data)

            if chunked:
                buf = leftover
                while True:
                    while b"\r\n" not in buf:
                        more = sock.recv(CHUNK_SIZE)
                        if not more:
                            raise OSError("Unexpected EOF in chunked header")
                        buf += more
                    size_line, buf = buf.split(b"\r\n", 1)
                    chunk_len = int(size_line.split(b";", 1)[0].strip(), 16)
                    if chunk_len == 0:
                        break
                    while len(buf) < chunk_len + 2:
                        more = sock.recv(CHUNK_SIZE)
                        if not more:
                            raise OSError("Unexpected EOF in chunked body")
                        buf += more
                        await asyncio.sleep(0)
                    write_chunk(buf[:chunk_len])
                    buf = buf[chunk_len + 2 :]
            else:
                if leftover:
                    if content_len is not None and len(leftover) > content_len:
                        leftover = leftover[:content_len]
                    write_chunk(leftover)
                while content_len is None or total < content_len:
                    to_read = (
                        CHUNK_SIZE
                        if content_len is None
                        else min(CHUNK_SIZE, content_len - total)
                    )
                    more = sock.recv(to_read)
                    if not more:
                        break
                    write_chunk(more)
                    await asyncio.sleep(0)
                if content_len is not None and total != content_len:
                    raise OSError(
                        f"Incomplete download: {total}/{content_len} bytes"
                    )
        finally:
            if out_file is not None:
                out_file.close()

        digest_hex = binascii.hexlify(sha.digest()).decode()
        body = b"".join(mem_parts) if mem_parts is not None else None
        return body, total, digest_hex
    finally:
        try:
            sock.close()
        except Exception:
            pass


def confirm_pending() -> None:
    """Finalize a pending OTA update after successful boot & MQTT connect."""
    if not _file_exists(OTA_PENDING_FILE):
        return
    try:
        os.remove(OTA_PENDING_FILE)
    except OSError:
        pass
    _rmtree(OTA_BACKUP_DIR)
    logger.info("ota", "OTA update confirmed online; cleaned up backup")


async def perform_ota(
    manifest_url: str,
    expected_version: str | None = None,
    status_cb=None,
) -> bool:
    """Download, verify SHA-256, stage, and atomically swap app files.

    Returns True when files were swapped and a reboot should follow.
    """
    def report(state: str, detail: str = "") -> None:
        if status_cb is not None:
            status_cb(state, detail)

    _rmtree(OTA_STAGING_DIR)
    try:
        report("downloading", "manifest")
        logger.info("ota", f"Fetching manifest from {manifest_url}")
        raw_manifest, _, _ = await _stream_to_file(manifest_url, dest_path=None)
        manifest = json.loads(raw_manifest.decode())
        if not isinstance(manifest, dict):
            raise ValueError("Manifest must be a JSON object")

        version = manifest.get("version")
        if expected_version and version != expected_version:
            raise ValueError(
                f"Manifest version mismatch: got {version}, expected {expected_version}"
            )

        base_url = manifest.get("base_url")
        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise ValueError("Manifest contains no files")

        validated = []
        for item in files:
            rel_path = item.get("path")
            sha256_hex = item.get("sha256")
            expected_size = item.get("size")
            file_url = item.get("url") or _resolve_file_url(
                manifest_url, base_url, rel_path
            )
            if not is_safe_ota_path(rel_path):
                raise ValueError(f"Unsafe or protected OTA path: {rel_path}")
            if not isinstance(sha256_hex, str) or len(sha256_hex) != 64:
                raise ValueError(f"Invalid sha256 for {rel_path}")
            validated.append(
                (rel_path, sha256_hex.lower(), expected_size, file_url)
            )

        report("downloading", f"0/{len(validated)}")
        for idx, (rel_path, expected_sha, expected_size, file_url) in enumerate(
            validated, start=1
        ):
            staged_path = f"{OTA_STAGING_DIR}/{rel_path}"
            _, actual_size, actual_sha = await _stream_to_file(
                file_url, dest_path=staged_path
            )
            if expected_size is not None and actual_size != int(expected_size):
                raise ValueError(
                    f"Size mismatch for {rel_path}: {actual_size} != {expected_size}"
                )
            if actual_sha != expected_sha:
                raise ValueError(f"SHA256 mismatch for {rel_path}")
            report("verifying", f"{idx}/{len(validated)}")

        report("applying", str(version or ""))
        _rmtree(OTA_BACKUP_DIR)
        backed_up = []
        for rel_path, _, _, _ in validated:
            staged_path = f"{OTA_STAGING_DIR}/{rel_path}"
            if _file_exists(rel_path):
                backup_path = f"{OTA_BACKUP_DIR}/{rel_path}"
                _ensure_dirs(backup_path)
                os.rename(rel_path, backup_path)
                backed_up.append(rel_path)
            _ensure_dirs(rel_path)
            os.rename(staged_path, rel_path)

        _ensure_dirs(OTA_PENDING_FILE)
        with open(OTA_PENDING_FILE, "w") as f:
            json.dump(
                {
                    "version": version,
                    "attempts": 0,
                    "files": [p for p, _, _, _ in validated],
                    "backed_up": backed_up,
                },
                f,
            )

        _rmtree(OTA_STAGING_DIR)
        logger.info("ota", f"OTA v{version} staged & applied; ready to reboot")
        report("rebooting", str(version or ""))
        return True
    except Exception as e:
        _rmtree(OTA_STAGING_DIR)
        logger.error("ota", f"OTA failed: {e}")
        report("error", str(e))
        return False
