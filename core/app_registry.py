PHASE2_PLANNED = ("video", "live", "podcast")
WEGAME = {"lolclient.exe": "英雄联盟", "league of legends.exe": "英雄联盟",
          "dnf.exe": "地下城与勇士", "naraka.exe": "永劫无间", "valheim.exe": "英灵神殿"}
IGNORE = ("steam.exe", "steamwebhelper.exe", "starrail.exe", "wegame.exe",
          "tgp_daemon.exe", "sguard64.exe", "gameoverlayui.exe", "steamservice.exe")


def entry(app_id, name, category, *names):
    game = category == "game"
    return dict(app_id=app_id, name=name, category=category, privacy="L2" if game else "L1",
                exe_names=names, exclude_args_or_titles="仅前台主窗，忽略后台、托盘与启动器",
                can_see=(["前台游戏名称", "有效游玩时长", "锁屏暂停"] +
                         (["临时核对程序路径与公开清单，不保存路径"] if app_id == "steam" else [])
                         if game else ["当前前台软件", "有效专注时长", "键鼠活跃或空闲暂停"]),
                cannot_see=["窗口标题与文档名", "代码、文档、工程正文与游戏画面", "剪贴板、截屏与私人聊天",
                            "键鼠输入内容"])


APPS = {a["app_id"]: a for a in (
    entry("jianying", "剪映", "creative", "jianyingpro.exe"),
    entry("photoshop", "Photoshop", "creative", "photoshop.exe"),
    entry("krita", "Krita", "creative", "krita.exe"),
    entry("blender", "Blender", "creative", "blender.exe"),
    entry("vscode", "VS Code", "study", "code.exe"),
    entry("wps", "WPS", "study", "wps.exe", "et.exe", "wpp.exe"),
    entry("word", "Word", "study", "winword.exe"),
    entry("steam", "Steam 游戏", "game"),
    entry("wegame", "WeGame 游戏", "game", *WEGAME),
)}
L1 = {exe: k for k, a in APPS.items() if a["privacy"] == "L1" for exe in a["exe_names"]}
