"""Validate the reviewed release in memory and prepare AuroraView dock assets."""

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

_ASSET = re.compile(
    r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]+\.(?:js|mjs|css|png|jpg|jpeg|svg|webp|woff2)"
)
_PACKAGE_LIMIT = 8 * 1024 * 1024


def verified_assets(archive, release):
    path = Path(archive)
    if release is None or path.name != release.filename:
        raise ValueError("A reviewed DCC Buddy web release is required")
    if path.stat().st_size > _PACKAGE_LIMIT:
        try:
            from dcc_assistant_host.motion_archive import read_pinned
        except ImportError as exc:
            raise ValueError("Archive size exceeds this SDK's limit") from exc
        members = read_pinned(path, release)
        files = {name: data for name, data in members.items() if _ASSET.fullmatch(name)}
    else:
        files = _small_assets(path, release)
    if "host.js" not in files:
        raise ValueError("DCC Buddy archive has missing modules")
    css = [name for name in files if name.startswith("assets/") and name.endswith(".css")]
    if not css:
        raise ValueError("DCC Buddy archive has no stylesheet")
    return files, css


def _small_assets(path, release):
    with path.open("rb") as source:
        data = source.read(_PACKAGE_LIMIT + 1)
    if len(data) > _PACKAGE_LIMIT or hashlib.sha256(data).hexdigest() != release.sha256:
        raise ValueError("DCC Buddy archive digest or size does not match")

    with zipfile.ZipFile(io.BytesIO(data)) as package:
        members = package.infolist()
        if len(members) > 512 or sum(item.file_size for item in members) > 32 * 1024 * 1024:
            raise ValueError("DCC Buddy archive exceeds asset limits")
        selected = [item for item in members if _ASSET.fullmatch(item.filename)]
        files = {item.filename: package.read(item) for item in selected}
        if len(files) != len(selected):
            raise ValueError("DCC Buddy archive has duplicate modules")
        return files


def dock_assets(unreal, files):
    assets = []
    for name, data in files.items():
        asset = unreal.AuroraViewDockAsset()
        asset.set_editor_property("relative_path", name)
        asset.set_editor_property("bytes", list(data))
        assets.append(asset)
    return assets


def trusted_fragment(bridge, stylesheets):
    """Give the bootstrap only to the document fenced by the native dock."""
    startup = bridge.bootstrap_script(packaged_document=True)
    css = json.dumps(stylesheets)
    return (
        "<style>html{color-scheme:dark;background:#181a20;color:#e5e7ed;"
        "font:14px system-ui}body{margin:0}#root>p{margin:16px}</style>"
        '<main id="root"><p>DCC Buddy · 正在连接</p></main>'
        "<script>"
        'const notice=document.querySelector("#root > p");'
        'notice.textContent="DCC Buddy · 正在加载资源";'
        f'for(const name of {css}){{const link=document.createElement("link");'
        'link.rel="stylesheet";link.href=new URL(name,window.auroraviewAssetBaseUrl).href;'
        'link.onerror=()=>{notice.textContent="DCC Buddy · 样式加载失败";};'
        "document.head.append(link);}"
        "let ready=false;window.auroraview.whenReady().then(()=>{ready=true;" + startup + "}"
        ',()=>{notice.textContent="DCC Buddy · 宿主桥接未就绪";});'
        'setTimeout(()=>{if(!ready)notice.textContent="DCC Buddy · 宿主桥接未就绪";},15000);'
        "</script>"
    )
