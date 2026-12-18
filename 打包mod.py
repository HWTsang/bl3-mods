# 把本目录里的 mod 源码打成 .sdkmod，放进 site/mods/，并刷新下载页 mods.html 里由本脚本生成的块
#   py mods/打包mod.py            打包 + 刷新 mods.html 的生成块
#   py mods/打包mod.py --check    只校验、不写文件(冒烟测试用): 源码和产物一致、SDK 包完好、生成块是最新的
# 在公开的源码仓里跑时旁边没有 site/，产物默认进 dist/，不碰网页。
#
# .sdkmod 就是一个 zip，里面只有一个和文件同名的根文件夹 —— SDK 按这条规则认 mod
# (sdk_mods/__main__.py 的 validate_file_in_mods_folder)，所以文件名不能带版本号。
# - 名字、版本号从各 mod 的 pyproject.toml 读，网页上不手填
# - 源码没变就不重写已有的 .sdkmod: 压缩结果随 zlib 版本变，重打一次哈希就变，网页上写的哈希也得跟着变
# - 包内时间戳写死 1980-01-01，同样的源码在哪台机器上打出来字节都一样
#
# mods.html 里 <!-- gen:名字 -->…<!-- /gen --> 之间是本脚本写的，别手改。
import hashlib, html, io, os, re, sys, tomllib, zipfile

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, '..', 'site')
OUT = os.path.join(SITE, 'mods') if os.path.isdir(SITE) else os.path.join(HERE, 'dist')
PAGE = os.path.join(SITE, 'mods.html')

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
# 一个生成块 = 起始标记行 + 若干"不是结束标记"的行 + 结束标记行。
# 正文一行一行地配([^\n]*\n): 写成 `.*?\n` 之类能跨行的写法, 两个块挨着时正则会越过第一个结束标记去接
# 下一个, 把后面整段(含别的生成块)都当成正文替换掉
GEN = re.compile(r'^([ \t]*)<!-- gen:([\w:-]+) -->\n(?:(?![ \t]*<!-- /gen -->)[^\n]*\n)*[ \t]*<!-- /gen -->',
                 re.M)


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


def entries(raw):
    """zip 里的全部文件: 包内路径 -> (大小, CRC) —— 比较两个包的内容用这个，不看压缩后的字节，不看排列顺序，
    也不看目录条目(手压的包带、脚本打的不带，SDK 两种都认)"""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return {i.filename: (i.file_size, i.CRC) for i in z.infolist() if not i.is_dir()}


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


def gen_blocks(mods, sdk):
    """mods.html 各生成块的内容(不带缩进)。下载地址带文件哈希的前 12 位: 内容一变地址就变，不吃旧缓存"""
    b = {}
    for mod, d in mods.items():
        b[f'ver:{mod}'] = f'<p class="ver">v{d["version"]} · {size_text(d["size"])}</p>'
        b[f'dl:{mod}'] = (f'<a class="dl" href="mods/{mod}.sdkmod?v={d["token"]}" download="{mod}.sdkmod">'
                          f'下载 {html.escape(d["name"])}</a>')
    b['sdk'] = (f'<a class="dl dl-sub" href="mods/{sdk["file"]}?v={sdk["token"]}" download="{sdk["file"]}">'
                f'下载 SDK v{SDK["version"]} · {size_text(sdk["size"])}</a>')
    b['sha'] = '<ul class="sha-list">' + ''.join(
        f'\n<li><b>{file}</b><code>{d["sha"]}</code></li>'
        for file, d in [(m + '.sdkmod', d) for m, d in mods.items()] + [(sdk['file'], sdk)]) + '\n</ul>'
    return b


def refresh(page, blocks):
    """把 page 里每个生成块换成新内容，缩进跟着标记原来那一行走"""
    def sub(m):
        indent, key = m.group(1), m.group(2)
        if key not in blocks:
            return m.group(0)
        body = '\n'.join(indent + line for line in blocks[key].split('\n'))
        return f'{indent}<!-- gen:{key} -->\n{body}\n{indent}<!-- /gen -->'
    return GEN.sub(sub, page)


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
        mods[mod] = dict(name=name, version=version, size=len(raw), sha=hashlib.sha256(raw).hexdigest())
        mods[mod]['token'] = mods[mod]['sha'][:12]

    sdk_path = os.path.join(OUT, SDK['file'])
    sdk_raw = open(sdk_path, 'rb').read() if os.path.exists(sdk_path) else b''
    sdk = dict(file=SDK['file'], size=len(sdk_raw), sha=hashlib.sha256(sdk_raw).hexdigest())
    sdk['token'] = sdk['sha'][:12]
    if sdk['sha'] != SDK['sha256']:
        bad.append(f'{SDK["file"]}: 缺失，或和官方 v{SDK["version"]} 发布包不一致(期望 SHA-256 {SDK["sha256"]})')

    if os.path.exists(PAGE):
        with open(PAGE, encoding='utf-8', newline='') as f:
            page = f.read()
        blocks = gen_blocks(mods, sdk)
        new = refresh(page, blocks)
        lost = [k for k in blocks if f'<!-- gen:{k} -->' not in new]
        if lost:      # 块被手改删了的话, 下面的比对永远不会发现, 单独报出来
            bad.append(f'mods.html 里缺生成块: {", ".join("gen:" + k for k in lost)}')
        if new.count('<!-- gen:') != page.count('<!-- gen:'):
            bad.append('mods.html 的生成块数量对不上(刷新前后应该一样多), 没有写文件')
        elif new != page:
            if check:
                bad.append('mods.html 的生成块不是最新的(跑一下 py mods/打包mod.py)')
            else:
                with open(PAGE, 'w', encoding='utf-8', newline='') as f:
                    f.write(new)
                print('已刷新 mods.html 的生成块')

    for mod, d in mods.items():
        print(f'  {mod}.sdkmod  v{d["version"]}  {size_text(d["size"])}  sha256 {d["sha"][:16]}…')
    print(f'  {SDK["file"]}  v{SDK["version"]}  {size_text(sdk["size"])}')
    if bad:
        print('*** 有问题 ***')
        for line in bad:
            print(' -', line)
        sys.exit(1)
    print('校验通过' if check else '完成')


if __name__ == '__main__':
    main()
