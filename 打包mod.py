# 把本目录里的 mod 源码打成 .sdkmod，放进 site/mods/，并刷新下载页 mods.html 和"给 AI 的安装说明"里由本脚本生成的部分
#   py mods/打包mod.py            打包 + 刷新生成块
#   py mods/打包mod.py --check    只校验、不写文件(冒烟测试用): 源码和产物一致、SDK 包完好、各处的生成块都是最新的
# 在公开的源码仓里跑时旁边没有 site/，产物默认进 dist/，不碰网页。
#
# .sdkmod 就是一个 zip，里面只有一个和文件同名的根文件夹 —— SDK 按这条规则认 mod
# (sdk_mods/__main__.py 的 validate_file_in_mods_folder)，所以文件名不能带版本号。
# - 名字、版本号从各 mod 的 pyproject.toml 读，网页上不手填
# - 源码没变就不重写已有的 .sdkmod：压缩结果随 zlib 版本变，重打一次哈希就变，网页上写的哈希也得跟着变
# - 包内时间戳写死 1980-01-01，同样的源码在哪台机器上打出来字节都一样
#
# 生成块：<!-- gen:名字 -->…<!-- /gen --> 之间（PowerShell 模板里是 # gen:名字 … # /gen）是本脚本写的，别手改。
# 发到线上的文件里不留标记。顺序有讲究：安装脚本里写着每个下载文件的哈希 → 说明里写着脚本自己的哈希 → 压缩包里是这两份。
import hashlib, html, io, os, re, sys, tomllib, zipfile

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, '..', 'site')
OUT = os.path.join(SITE, 'mods') if os.path.isdir(SITE) else os.path.join(HERE, 'dist')
PAGE = os.path.join(SITE, 'mods.html')

SITE_URL = 'https://bl3.zl66.xyz'
AI_SRC = os.path.join(HERE, '..', 'ai-install', 'bl3-travelkit-install')    # 给 AI 的安装脚本和说明的模板(只在站点仓库里有)
AI_DIR = os.path.join(SITE, 'mods', 'ai', 'bl3-travelkit-install')          # 渲染后放在这里, 再打成一个 zip
AI_ZIP = os.path.join(SITE, 'mods', 'ai', 'bl3-travelkit-install.zip')
AI_URL = SITE_URL + '/mods/ai/bl3-travelkit-install'
PROMPT_HEAD = ('请帮我把无主之地3的 Travel Kit、Cheat Kit、Chest Radar 和 Networking 装到这台电脑的游戏里。'
               '下面是写给 AI 的安装说明，请完整读完再动手，一步一步做；每一步做完用一两句话告诉我结果。\n\n---\n\n')
DESC = {
    'TravelKit': 'F7 传送到地图上的图钉，F6 召唤载具',
    'CheatKit': '加钱、加铱金，解锁栏位、升级 SDU、解锁全部载具和部件',
    'ChestRadar': '把附近还没开过的红箱标在小地图和区域地图上',
    'networking': '联机支持库',
}

# SDK 是所有 mod 的前置。不自己打包，只核对和官方发布包一字不差
# https://github.com/bl-sdk/oak-mod-manager/releases/tag/v1.11
SDK = {
    'file': 'bl3-sdk.zip', 'version': '1.11',
    'sha256': '7b709130353ea50b58294cc2ecb54b124160b8c9bdf89634a1f5386f67de4055',
    'url': 'https://github.com/bl-sdk/oak-mod-manager/releases/tag/v1.11',
}
SKIP_DIRS = {'__pycache__', '.git', 'settings'}    # 运行时生成的设置和缓存不是源码
SKIP_FILES = {'.DS_Store', 'Thumbs.db'}
EPOCH = (1980, 1, 1, 0, 0, 0)


class Raw(str):
    """原样放的生成块，不跟着缩进：放进 <pre> 的文字，缩进会被一起复制走"""


def marker(mark):
    """认一个生成块：起始标记行 + 若干"不是结束标记"的行 + 结束标记行。
    正文一行一行地配([^\n]*\n)：写成 `.*?\n` 之类能跨行的写法，相邻的块会被越过第一个结束标记接下去，整段都被当成正文"""
    p, s = (re.escape(x) for x in mark)
    return re.compile(rf'^([ \t]*){p}gen:([\w:-]+){s}\n(?:(?![ \t]*{p}/gen{s})[^\n]*\n)*[ \t]*{p}/gen{s}', re.M)


MARK_HTML, MARK_PS = ('<!-- ', ' -->'), ('# ', '')


def fill(text, blocks, mark):
    """把 text 里每个生成块换成 blocks 给的新内容，缩进跟着标记原来那一行走"""
    p, s = mark

    def sub(m):
        indent, key = m.group(1), m.group(2)
        if key not in blocks:
            return m.group(0)
        val = blocks[key]
        body = str(val) if isinstance(val, Raw) else '\n'.join(indent + line for line in val.split('\n'))
        return f'{indent}{p}gen:{key}{s}\n{body}\n{indent}{p}/gen{s}'
    return marker(mark).sub(sub, text)


def strip_marks(text, mark):
    p, s = mark
    return re.sub(rf'^[ \t]*{re.escape(p)}(?:gen:[\w:-]+|/gen){re.escape(s)}[ \t]*\n?', '', text, flags=re.M)


def read_text(path):
    """统一成 LF 再处理：仓库在 Windows 上检出是 CRLF、别处是 LF，不统一的话哈希和比对都会飘"""
    with open(path, encoding='utf-8', newline=None) as f:
        return f.read()


def mod_dirs():
    """每个带 pyproject.toml 的子目录是一个 mod；目录名 = 包里的根文件夹名 = .sdkmod 的文件名"""
    return sorted(d for d in os.listdir(HERE) if os.path.isfile(os.path.join(HERE, d, 'pyproject.toml')))


def read_meta(mod):
    """pyproject 里给 mod 菜单看的名字和版本号: [tool.sdkmod] 有 version 就用它，没有就用 [project] 的(和 SDK 读法一致)"""
    with open(os.path.join(HERE, mod, 'pyproject.toml'), 'rb') as f:
        proj = tomllib.load(f)
    sdk = proj.get('tool', {}).get('sdkmod', {})
    ver = sdk.get('version') or proj['project']['version']
    return sdk['name'], '.'.join(str(x) for x in ver) if isinstance(ver, (list, tuple)) else str(ver)


def sources(mod):
    """mod 的全部源码文件: (包内路径, 本机路径)，按路径排好序，跳过运行时杂物"""
    out = []
    for root, dirs, names in os.walk(os.path.join(HERE, mod)):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(names):
            if name in SKIP_FILES or name.endswith('.pyc'):
                continue
            path = os.path.join(root, name)
            out.append((os.path.relpath(path, HERE).replace(os.sep, '/'), path))
    return out


def pack(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for arc, path in files:
            info = zipfile.ZipInfo(arc, EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED     # 自己建的 ZipInfo 默认是"只存不压"
            info.external_attr = 0o100644 << 16      # 标成普通文件(解压工具认这一位)
            with open(path, 'rb') as f:
                z.writestr(info, f.read())
    return buf.getvalue()


def zip_bytes(files):
    """{包内路径: 内容} → zip。时间戳写死，同样的内容打出来字节一样"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for arc in sorted(files):
            info = zipfile.ZipInfo(arc, EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            z.writestr(info, files[arc])
    return buf.getvalue()


def entries(raw):
    """zip 里的全部文件: 包内路径 -> (大小, CRC) —— 比较两个包的内容用这个，不看压缩后的字节，不看排列顺序，
    也不看目录条目(手压的包带、脚本打的不带，SDK 两种都认)"""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return {i.filename: (i.file_size, i.CRC) for i in z.infolist() if not i.is_dir()}


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def sdk_accepts(path, stem):
    """SDK 认不认这个包: 顶层只有一个条目，名字和文件名(去后缀)相同。照搬 validate_file_in_mods_folder 的判断"""
    try:
        it = zipfile.Path(path).iterdir()
        first = next(it, None)
        return first is not None and first.name == stem and next(it, None) is None
    except (zipfile.BadZipFile, OSError):
        return False


def size_text(n):
    kb = n / 1024
    if kb >= 1024:
        return f'{kb / 1024:.0f} MB'
    return f'{kb:.1f} KB' if kb < 10 else f'{kb:.0f} KB'


def items(mods, sdk):
    """下载文件排成一队: SDK 在前(它是前提), 后面是各 mod。每项带名字、版本、说明、哈希和线上地址"""
    out = [dict(file=SDK['file'], version=SDK['version'],
                what=f"Python SDK v{SDK['version']}，官方安装包的原样副本，所有 mod 的前提", sha=sdk['sha'])]
    for mod, d in mods.items():
        out.append(dict(file=mod + '.sdkmod', version=d['version'], what=f"{d['name']} v{d['version']}：{DESC.get(mod, '')}", sha=d['sha']))
    for it in out:
        it['url'] = f"{SITE_URL}/mods/{it['file']}?v={it['sha'][:12]}"
    return out


def page_blocks(mods, sdk):
    """mods.html 各生成块。下载地址带文件哈希的前 12 位: 内容一变地址就变，不吃旧缓存"""
    b = {}
    for mod, d in mods.items():
        b[f'ver:{mod}'] = f'<p class="ver">v{d["version"]} · {size_text(d["size"])}</p>'
        b[f'dl:{mod}'] = (f'<a class="dl" href="mods/{mod}.sdkmod?v={d["token"]}" download="{mod}.sdkmod">'
                          f'下载 {html.escape(d["name"])}</a>')
    b['sdk'] = (f'<a class="dl dl-sub" href="mods/{sdk["file"]}?v={sdk["token"]}" download="{sdk["file"]}">'
                f'下载 SDK v{SDK["version"]} · {size_text(sdk["size"])}</a>')
    b['sha'] = '<ul class="sha-list">' + ''.join(
        f'\n<li><b>{it["file"]}</b><code>{it["sha"]}</code></li>' for it in items(mods, sdk)) + '\n</ul>'
    return b


def build_ai(mods, sdk, check, bad):
    """给 AI 的: 安装脚本 → 说明(SKILL.md) → 压缩包, 再给页面两块(按钮、发给 AI 的原话)。返回页面的生成块"""
    if not os.path.isdir(AI_SRC):
        bad.append(f'缺模板目录 {os.path.relpath(AI_SRC, HERE)}')
        return {}
    queue = items(mods, sdk)
    ps = strip_marks(fill(read_text(os.path.join(AI_SRC, 'install.ps1')),
                          {'files': '$FILES = @(\n' + '\n'.join(
                              f"    @{{ File = '{it['file']}'; Version = '{it['version']}'; Url = '{it['url']}'; Sha256 = '{it['sha']}' }}"
                              for it in queue) + '\n)'},
                          MARK_PS), MARK_PS)
    if not ps.isascii():
        bad.append('install.ps1 模板里有非 ASCII 字符(PowerShell 5.1 读不带 BOM 的 UTF-8 会乱码)')
    table = ('| 文件 | 是什么 | SHA-256 |\n|---|---|---|\n' +
             ''.join(f"| `{it['file']}` | {it['what']} | `{it['sha']}` |\n" for it in queue))
    skill = strip_marks(fill(read_text(os.path.join(AI_SRC, 'SKILL.md')), {
        'files-table': table.rstrip('\n'),
        'cmd-download': f'curl.exe --location --fail --output install.ps1 {AI_URL}/install.ps1',
        'script-sha256': sha256(ps.encode('utf-8')),
        'manual-urls': '\n'.join(f"- {it['url']}" for it in queue),
    }, MARK_HTML), MARK_HTML).rstrip('\n') + '\n'
    files = {'SKILL.md': skill.encode('utf-8'), 'install.ps1': ps.encode('utf-8')}
    packed = zip_bytes({'bl3-travelkit-install/' + name: data for name, data in files.items()})
    if os.path.exists(AI_ZIP) and entries(open(AI_ZIP, 'rb').read()) == entries(packed):
        packed = open(AI_ZIP, 'rb').read()          # 内容没变就留原来的字节
    for name, data in files.items():
        put_bytes(os.path.join(AI_DIR, name), data, check, bad)
    put_bytes(AI_ZIP, packed, check, bad)
    body = skill.split('---', 2)[2].lstrip('\n')    # 去掉开头 name/description 那几行
    return {
        'ai-actions': ('<div class="ai-actions">\n'
                       '<button type="button" class="dl dl-sub" id="copyAiBtn">复制这段话</button>\n'
                       f'<a class="dl dl-sub" href="mods/ai/bl3-travelkit-install.zip?v={sha256(packed)[:12]}" '
                       'download="bl3-travelkit-install.zip">下载 skill 压缩包</a>\n</div>'),
        'ai-prompt': Raw(f'<pre class="ai-prompt" id="aiPrompt">{html.escape(PROMPT_HEAD + body, quote=False)}</pre>'),
    }


def put_bytes(path, data, check, bad):
    """内容没变就不写；--check 时只比对"""
    old = open(path, 'rb').read() if os.path.exists(path) else None
    if old == data:
        return
    if check:
        bad.append(f'{os.path.relpath(path, HERE)} 不是最新的(跑一下 py mods/打包mod.py)')
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)
    print(f'已更新 {os.path.relpath(path, HERE)}')


def main():
    check = '--check' in sys.argv
    bad = []
    os.makedirs(OUT, exist_ok=True)

    mods = {}
    for mod in mod_dirs():
        fresh = pack(sources(mod))
        path = os.path.join(OUT, mod + '.sdkmod')
        raw = open(path, 'rb').read() if os.path.exists(path) else None
        if raw is None or entries(raw) != entries(fresh):
            if check:
                bad.append(f'{mod}: 源码和 {os.path.relpath(path, HERE)} 对不上(改了源码没重新打包？)')
                continue
            raw = fresh
            with open(path, 'wb') as f:
                f.write(raw)
            print(f'已打包 {os.path.relpath(path, HERE)}')
        if not sdk_accepts(path, mod):
            bad.append(f'{mod}.sdkmod: SDK 认不了(顶层应该只有一个叫 {mod} 的文件夹)')
        name, version = read_meta(mod)
        mods[mod] = dict(name=name, version=version, size=len(raw), sha=sha256(raw))
        mods[mod]['token'] = mods[mod]['sha'][:12]

    sdk_raw = open(os.path.join(OUT, SDK['file']), 'rb').read() if os.path.exists(os.path.join(OUT, SDK['file'])) else b''
    sdk = dict(file=SDK['file'], size=len(sdk_raw), sha=sha256(sdk_raw))
    sdk['token'] = sdk['sha'][:12]
    if sdk['sha'] != SDK['sha256']:
        bad.append(f'{SDK["file"]}: 缺失，或和官方 v{SDK["version"]} 发布包不一致(期望 SHA-256 {SDK["sha256"]})')

    if os.path.isdir(SITE):
        blocks = page_blocks(mods, sdk)
        blocks.update(build_ai(mods, sdk, check, bad))
        page = read_text(PAGE)
        new = fill(page, blocks, MARK_HTML)
        lost = [k for k in blocks if f'<!-- gen:{k} -->' not in new]
        if lost:      # 块被手改删了的话, 下面的比对永远不会发现, 单独报出来
            bad.append(f'mods.html 里缺生成块: {", ".join("gen:" + k for k in lost)}')
        if new.count('<!-- gen:') != page.count('<!-- gen:'):
            bad.append('mods.html 的生成块数量对不上(刷新前后应该一样多), 没有写文件')
        elif new != page:
            if check:
                bad.append('mods.html 的生成块不是最新的(跑一下 py mods/打包mod.py)')
            else:
                with open(PAGE, 'w', encoding='utf-8', newline='\n') as f:
                    f.write(new)
                print('已刷新 mods.html 的生成块')

    for mod, d in mods.items():
        print(f'  {mod}.sdkmod  v{d["version"]}  {size_text(d["size"])}  sha256 {d["sha"][:16]}…')
    print(f'  {SDK["file"]}  v{SDK["version"]}  {size_text(sdk["size"])}')
    if os.path.isdir(SITE):
        script = os.path.join(AI_DIR, 'install.ps1')
        if os.path.exists(script):
            print(f'  ai/bl3-travelkit-install: SKILL.md + install.ps1 (sha256 {sha256(open(script, "rb").read())[:16]}…) + zip')
    if bad:
        print('*** 有问题 ***')
        for line in bad:
            print(' -', line)
        sys.exit(1)
    print('校验通过' if check else '完成')


if __name__ == '__main__':
    main()
