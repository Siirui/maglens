"""Manage MagLens accounts (stored in <data_dir>/auth.json).

    python -m maglens.users add siri --role admin      # prompts for a password
    python -m maglens.users add friend                  # reader by default
    python -m maglens.users passwd friend
    python -m maglens.users remove friend
    python -m maglens.users scope trial 387f45a7acf6    # reader may only open these issue ids
    python -m maglens.users scope trial                 # every issue again
    python -m maglens.users shared trial on              # password posted publicly (the 小红书 trial account)
    python -m maglens.users invite-expiry BETA2026 --forever  # an existing code with no end date (places stay)
    python -m maglens.users invite-expiry BETA2026 --days 30  # valid 30 more days from now
    python -m maglens.users list
"""
from __future__ import annotations

import argparse
import getpass
import sys

from .auth import BAD_NAME, ROLES, Auth, AuthFileError, name_ok, weak_password
from .config import load_config
from .reading import ReadingState


def _ask_password() -> str:
    while True:
        pw = getpass.getpass("密码: ")
        if why := weak_password(pw):
            print(why + "。")
            continue
        if pw != getpass.getpass("再输一次: "):
            print("两次不一致。")
            continue
        return pw


def _invite_line(inv: dict) -> str:
    import time
    until = "不限期" if Auth.invite_no_end(inv) else "到 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(inv["expires"]))
    return (f"{inv['code']}\t{Auth.invite_state(inv)}\t{len(inv['used'])} / {inv['max']} 人\t{until}\t"
            + ("试读" if inv.get("trial", True) else "全部杂志") + (f"\t{inv['note']}" if inv.get("note") else ""))


def main(argv=None):
    try:
        _main(argv)
    except AuthFileError as e:  # auth.json unreadable right now: say so, no traceback, nothing saved
        sys.exit(str(e))


def _main(argv=None):
    ap = argparse.ArgumentParser(description="管理 MagLens 账号")
    ap.add_argument("--data-dir", help="数据目录（默认读 config.toml，部署时指向 dist 目录）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="新增账号（已存在则改密码和角色，读者原有的期数限制保留，用 scope 修改）")
    a.add_argument("name")
    a.add_argument("--role", choices=ROLES, default="reader")
    p = sub.add_parser("passwd", help="修改密码")
    p.add_argument("name")
    r = sub.add_parser("remove", help="删除账号")
    r.add_argument("name")
    s = sub.add_parser("scope", help="限定读者能看的杂志（不填 id 就是全部）")
    s.add_argument("name")
    s.add_argument("mags", nargs="*", help="杂志 id（list 里能看到）")
    s.add_argument("--trial", action="store_true", help="试读：只能看每种杂志最新翻完的几期（config.toml 的 [trial]），出新刊自动跟着换")
    sub.add_parser("list", help="列出账号和杂志 id")
    sh = sub.add_parser("shared", help="公用账号：on 密码会公开发出去（进度存在各自浏览器、不能改密码、输错不锁）/ off 一个人的")
    sh.add_argument("name")
    sh.add_argument("state", choices=["on", "off"])
    iv = sub.add_parser("invite-expiry", help="只改已有邀请码的有效期（码在「用户」页里建）：--forever 不限期 / "
                                              "--days N 从现在起再 N 天；名额不变")
    iv.add_argument("code")
    when = iv.add_mutually_exclusive_group(required=True)
    when.add_argument("--forever", action="store_true", help="不限期：名额用完或者停用才失效")
    when.add_argument("--days", type=int, help="从现在起再这么多天（1–365）")
    g = sub.add_parser("guest", help="游客访问：on 开（登录页出现「先随便看看」）/ off 关（所有游客立刻退出）")
    g.add_argument("state", choices=["on", "off"])
    args = ap.parse_args(argv)

    cfg = load_config(data_dir=args.data_dir)
    auth = Auth(cfg.data_dir / "auth.json")
    if args.cmd == "add":
        if args.name not in auth.users and not name_ok(args.name):  # before asking for a password
            sys.exit(BAD_NAME)
        try:
            auth.set_user(args.name, _ask_password(), args.role, keep_scope=True)
        except ValueError as e:
            sys.exit(str(e))
        u = auth.users[args.name]
        mags, trial = u.get("mags"), bool(u.get("trial", False))
        print(f"已保存 {args.name}（{args.role}） → {auth.path}" + ("，仍然是试读账号" if trial else
              "" if mags is None else f"，仍然只能看：{' '.join(mags) or '（无）'}"))
    elif args.cmd == "passwd":
        if args.name not in auth.users:
            sys.exit(f"没有这个账号：{args.name}")
        try:
            auth.set_user(args.name, _ask_password(), auth.users[args.name]["role"], keep_scope=True, keep_role=True)
        except KeyError:
            sys.exit(f"没有这个账号：{args.name}")
        print("密码已更新")
    elif args.cmd == "remove":
        if auth.remove_user(args.name):
            ReadingState(cfg.data_dir / "reading.json").forget(args.name)  # same as removing it on the web
            print("已删除")
        else:
            print(f"没有这个账号：{args.name}")
    elif args.cmd == "shared":
        if args.name not in auth.users:
            sys.exit(f"没有这个账号：{args.name}")
        try:
            auth.set_shared(args.name, args.state == "on")
        except ValueError as e:
            sys.exit(str(e))
        print(f"{args.name} 现在是" + ("公用账号" if args.state == "on" else "一个人的账号"))
    elif args.cmd == "invite-expiry":
        if args.days is not None and not 1 <= args.days <= 365:
            sys.exit("有效期 1–365 天，或者用 --forever")
        if not auth.set_invite_expiry(args.code, None if args.forever else args.days):
            sys.exit(f"没有这个邀请码：{args.code}")
        print(_invite_line(auth.find_invite(args.code)))
    elif args.cmd == "guest":
        if not auth.users:
            sys.exit("还没有账号：先 add 一个管理员，游客模式才有意义")
        auth.set_guest(args.state == "on")
        print("游客访问已开启" if auth.guest else "游客访问已关闭，所有游客已退出")
    elif args.cmd == "scope":
        if args.name not in auth.users:
            sys.exit(f"没有这个账号：{args.name}")
        if auth.users[args.name]["role"] == "admin":
            sys.exit("管理员可以看所有杂志，不需要限定")
        if args.trial and args.mags:
            sys.exit("--trial 和杂志 id 只能二选一")
        if args.mags:
            from .store import Store, available
            known = ({m["id"] for m in Store(cfg.db_path, pages_dir=cfg.data_dir / "pages", recover=False).magazines()
                      if available(m)} if cfg.db_path.exists() else set())
            bad = [x for x in args.mags if x not in known]
            if bad:
                sys.exit(f"没有这些已翻完的杂志 id：{' '.join(bad)}（用 list 查看）")
        auth.set_mags(args.name, args.mags or None, args.trial)
        print(f"{args.name} 可以看：" + ("每种杂志最新的几期（试读）" if args.trial else ' '.join(args.mags) if args.mags else '全部'))
        if (args.trial or args.mags) and not Auth.is_shared(auth.users[args.name]) and not auth.users[args.name].get("invite"):
            print(f"提醒：{args.name} 是一个人的账号。要把密码公开发出去（比如小红书试读），再运行 shared {args.name} on")
    else:
        if not auth.users:
            print("还没有账号（未启用登录，本地访问时所有人都是管理员）")
        for u in auth.users.values():
            scope = "试读（每种最新几期）" if u.get("trial") else "全部" if u.get("mags") is None else " ".join(u["mags"]) or "（无）"
            print(f"{u['name']}\t{u['role']}\t{scope}" + ("\t公用" if Auth.is_shared(u) else ""))
        if auth.invites:
            print("\n邀请码：")
            for inv in sorted(auth.invites.values(), key=lambda i: i["created"]):
                print("  " + _invite_line(inv))
        if cfg.db_path.exists():
            from .store import Store
            print("\n杂志 id：")
            for m in Store(cfg.db_path, pages_dir=cfg.data_dir / "pages", recover=False).magazines():
                print(f"  {m['id']}\t{m['title']}")


if __name__ == "__main__":
    main()
