# bl3-mods

无主之地3（Borderlands 3）PC 版的四个 mod，Python SDK mod，作者 zl66xyz。

- **Travel Kit**：在地图上放个图钉，按 F7 直接传送过去；按 F6 在脚下召出当前预设的载具。进了别人的房也能用，传送和召唤由主机代做。
- **Cheat Kit**：加钱、加铱金；解锁武器栏 3/4、职业模组栏、遗物栏；背包、银行、弹药的 SDU 一级一级升或一键升满；解锁全部载具和部件。改动会存进存档，没有撤销。
- **Chest Radar**：把附近已加载、还没开过的红箱标在小地图和区域地图上，开箱后图标消失。
- **Networking**：让 mod 能在联机的几个人之间传消息的支持库。Travel Kit 联机时靠它，自己一个人玩用不上。

下载和安装说明见 <https://bl3.zl66.xyz/mods.html>。都要先装
[Python SDK](https://github.com/bl-sdk/oak-mod-manager/releases)（只支持 PC 版 Steam / Epic，Game Pass 版装不了）。

## 自己打包

需要 Python 3.11 以上，在本目录运行：

```
py 打包mod.py
```

产物在 `dist/<名字>.sdkmod`，放进游戏的 `sdk_mods` 文件夹就能用。`.sdkmod` 是一个 zip，
里面只有一个和文件同名的根文件夹，所以文件名不要改。

## 目录

| 路径 | 说明 |
|---|---|
| `TravelKit/` | Travel Kit 的源码 |
| `CheatKit/` | Cheat Kit 的源码 |
| `ChestRadar/` | Chest Radar 的源码 |
| `networking/` | Networking 的源码 |
| `打包mod.py` | 把每个子目录打成 `.sdkmod`；加 `--check` 只校验不写文件 |

## 许可证

| 目录 | 许可证 | 来源 |
|---|---|---|
| `TravelKit/` | GPL-3.0（见目录里的 `LICENSE`） | 载具部分的召唤逻辑来自 Yeti 的 Pocket Vehicles |
| `CheatKit/` | GPL-3.0（见目录里的 `LICENSE`） | 加钱、升 SDU 的调用方式对照过 Pyrex 的 Bonk Utilities |
| `ChestRadar/` | GPL-3.0（见目录里的 `LICENSE`） | |
| `networking/` | LGPL-3.0（见目录里的 `LICENSE`） | 从 [Oak Mod Manager](https://github.com/bl-sdk/oak-mod-manager) 的 networking 模块移植 |

## 问题反馈

装不上、按键没反应，请提 Issue，并附上游戏目录里对应的日志：
`sdk_mods\settings\TravelKit\diag.log`、`sdk_mods\settings\CheatKit\diag.log`、
`sdk_mods\settings\ChestRadar\diag.log`、`sdk_mods\settings\networking\diag.log`。
联机问题时两台电脑的都要。
