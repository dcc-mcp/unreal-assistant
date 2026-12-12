"""Validate the reviewed release in memory and prepare AuroraView dock assets."""

import json

from ._web import read_archive


def verified_assets(archive, release):
    if release is None:
        raise ValueError("A reviewed DCC Buddy web release is required")
    _, files, styles = read_archive(archive, release)
    assets = {k: v for k, v in files.items() if k == "host.js" or k.startswith("assets/")}
    return assets, styles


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
