---
name: wardrobe-episode
description: 做或更新 MagLens「电影衣橱」的一期：考据服装、找海报和剧照、写 episode.yaml、标圆点、导入测试副本、截图检查，给用户看过、用户同意后再上线。用户提到电影衣橱、换一部电影做新的一期、给某一期加剧照、海报或造型、改圆点位置、改简介或单品说明、重新导入 ouatih 之类的期号时都用这个 skill，哪怕没说「流程」或「pipeline」。Use for any MagLens film-wardrobe (wardrobe channel) episode work: a new film, more stills/posters/looks, pin fixes, episode text edits, re-import, or taking an episode live.
---

# 电影衣橱：做新的一期，或者更新一期

一期是一部电影。页面先讲「这部电影讲什么」和主要人物（几个就放几个），再看「海报和剧照里的穿搭」：每张图上有编号圆点，点开是那件单品，
旁边是这套造型的「今天怎么穿」。内容全写在手绘工作区的一个 yaml 里，导入以后网站只读。

## 东西在哪

| 什么 | 在哪 |
|---|---|
| 一期的全部内容 | `~/Projects/maglens-hand-drawn/episodes/<期号>/episode.yaml`（工作区是本机 git 仓库，没有远端） |
| 海报、剧照原图 | `~/Projects/maglens-hand-drawn/assets/<期号>/posters/`、`stills/`（不进 git，按 yaml 的 `source` 能再下） |
| 给人看的流程说明 | 工作区的 `PIPELINE.md`；画手绘的说明 `AGY.md` |
| 导入 | `~/Projects/maglens/maglens/wardrobe.py`：`python -m maglens.wardrobe [--data-dir D] import <工作区>/episodes/<期号>`（`--data-dir` 写在子命令前面）；还有 `list`、`withdraw` |
| 正式数据 | `~/.maglens/wardrobe/<期号>/`。**任何会话下次跑 `deploy/sync.sh`，这里的每一期都会上线**，所以没定稿的内容只导入测试副本 |
| 页面代码 | `web/app.js` 里 film wardrobe 那一段、`web/style.css` 里 `#wardrobe` 那一段 |
| 以前做了什么、为什么 | `docs/DEVLOG.md` 里标题带「电影衣橱」的几条 |

命令都在 `~/Projects/maglens` 下用 `.venv/bin/python` 跑（里面有 Pillow、PyYAML、Playwright）。本 skill 的脚本在 `.claude/skills/wardrobe-episode/scripts/`。
下面的 `$SCRATCH` 指本会话的 scratchpad 目录：截图、网格图、总览图、测试副本这些临时的东西都放那里，不放进两个仓库。

## 用户定下的规矩

这些是用户看过成品以后定的，每条都有原因；拿不准的时候按原因判断。

- **先只用真海报和剧照，不画手绘**（2026-12-04）：真图更直观，手绘以后效果好再加。agy 暂停：没有用户的新指令，不出 manifest，也不让 agy 跑。
- **先讲电影和人物，再看穿搭**（2026-12-04）：不了解这部片的人一上来看穿搭分析会一头雾水。简介不剧透结局。
- **每套造型只在一张图上出现**（2026-12-05）：重复的图让人觉得内容少。同一套衣服的第二张图不放，宁可多找片里别的造型；一张图上有两个人，两个人的造型都算这张。
- **多样**（2026-12-05）：同一个人颜色、材质差不多的几套（几件棕色皮的）只留最有代表性的，多找不一样的。
- **各地海报设计明显不同才放**（2026-12-04）：只换了片名字体、或是已有海报换了字的不放。
- **只放主要人物，人数不定**（2026-12-07）：用户要的是主角，不是凑够三个。按演员表和影评判断故事围着谁转（主演、戏份），
  朋友、孩子这类配角不放，只有配角的图也不放；同一张图上有配角时，说明里提一句是谁就行，不标圆点。人物卡按人数自动排（1、2、4 个是宽卡两栏，3 个和 5 个以上三栏）。
- **角色海报（大头照）不进图列表**，只当人物卡的头像（`portrait`），免得重复。
- **海报和剧照可以发布**（用户 2026-12-04 同意）。截图的黑边可以裁，画面本身不改，水印不去。
- **拦脚本的网站不绕**：Cloudflare 验证、豆瓣这类，把要的图列出来，请用户在浏览器里存。
- **不编**：查不到出处的品牌和型号写 `tier: inferred`（网站上显示「推测」）；剧照里新找的造型只写看得见的。
- **上线前先问用户**：新内容先给用户看截图，用户同意了再导入正式数据、同步上线。

## 流程

先建一个任务清单照着走。更新已有的一期时，从相关的那一步开始，但第 6–8 步每次都要做。

### 1. 开工

- **新的一期**：期号用英文片名的缩写（小写，比如 `ouatih`）。建 `episodes/<期号>/`、`assets/<期号>/posters/`、`assets/<期号>/stills/`，
  yaml 照 `references/yaml.md` 的骨架写，ouatih 那份是完整的例子。文件夹名和 yaml 的 `episode_id` 用同一个期号：网站、脚本都按 `episode_id` 认。
- **更新一期**：先读那一期的 yaml（`posters` 和每个角色的 `looks`），列出现在每张图上是哪几套造型，后面加图时对着它查重。

### 2. 考据

看 `references/sourcing.md` 的「考据」：按角色派 web-fetch 子 agent，在同一条消息里并行跑，模板在那份文件最后。
得到每个角色的造型清单：哪场戏、日期、从头到脚的单品、每条的出处。

### 3. 找图、挑图

看 `references/sourcing.md` 的「海报」和「剧照」。候选图下载到 `assets/<期号>/…`，用总览图挑：

```bash
.venv/bin/python .claude/skills/wardrobe-episode/scripts/sheet.py $SCRATCH/cand <候选图的文件夹> --cols 6
```

用 Read 看总览图。给每套造型挑一张图，记下每张图上谁穿哪套，确认没有一套出现在两张图上。

### 4. 写 yaml

字段、上限和文案规矩都在 `references/yaml.md`。每张图写 `kind`、`label`、`note`、`source`、`cast`、`pins`；
每套造型写 `label`、`when`、`vibe`、`formula`、`palette`、单品（`annotations`）和 `how_to_wear`。

### 5. 标圆点

```bash
.venv/bin/python .claude/skills/wardrobe-episode/scripts/grid.py <图> $SCRATCH/grid_<图id>.jpg
```

用 Read 看网格图，读出每件衣服中心的坐标，写进 `pins`。导入以后（第 6 步）再画回去逐张看：

```bash
.venv/bin/python .claude/skills/wardrobe-episode/scripts/pinsheet.py $SCRATCH/wdtest/data <期号> $SCRATCH/pins [--only id,id]
```

每张都用 Read 看：点在不在那件衣服上，编号对不对，有没有压着水印或片名字。脚本还会粗略列出在手机上会挨在一起的点（按微信里 360 宽的手机算，连圆点的外圈），挪开；这只是粗查，更小的手机上会更挤，没报的也还要看图。改了再导入、再画，直到都对。

### 6. 导入测试副本，看页面

```bash
sh .claude/skills/wardrobe-episode/scripts/preview.sh <期号> $SCRATCH/wdtest
```

它把这一期导入 `$SCRATCH/wdtest/data`（不碰 `~/.maglens`），在 http://127.0.0.1:8766/ 起一个只读预览（已经起了就直接用）。
**把导入打印的每一条提示都读一遍**：没标圆点的单品（网站上看不到）、找不到的图、超了上限被去掉的、打不开的出处。该改的改掉；
剧照里被挡住、确实标不了的单品可以留着，但要在给用户的汇报里说。

然后截图：

```bash
.venv/bin/python .claude/skills/wardrobe-episode/scripts/shots.py $SCRATCH/shots --slug <期号> --pics all --sizes d1440,phone
.venv/bin/python .claude/skills/wardrobe-episode/scripts/shots.py $SCRATCH/shots --slug <期号> --pics 0,last --sizes d1280,d1024,android
```

新加或改过的图每张都用 Read 看（电脑和手机各一遍），深色模式和 1024 宽至少看两张。脚本打印的脚本错误、横向溢出要是 none / False。

### 7. 收尾

- **工作区提交**：`cd ~/Projects/maglens-hand-drawn && git add episodes/<期号> && git commit`，英文祈使句，结尾带本会话要求的署名行。图不进 git。
- **规矩变了**（用户新定了一条）：写进本文件的「用户定下的规矩」（带日期和原因），也写进工作区的 `PIPELINE.md`。
- **DEVLOG**：在 `docs/DEVLOG.md` 的「这次做了什么」加一条（中文，写清楚加了什么、为什么、怎么检查的、还看不到的单品），更新「当前状态」里电影衣橱那一行。
- **改了网站代码**（`wardrobe.py`、`app.js`、`style.css`）：照 `CLAUDE.md` 的「做完一件事之后」走（功能分支、测试、pyflakes、code review 到没问题）。改 `maglens/*.py` 以后要重启 8766 的预览。

### 8. 给用户看，用户同意后上线

- 用 SendUserFile 把截图发给用户：新的一期发电脑和手机的几张；更新一期发改之前和改之后的对照。附上一段汇报：加了什么、去掉了什么、哪些单品还看不到、哪些事实没核对过。
- 问用户要不要上线。**用户明确同意以后**：
  1. 导入正式数据：`.venv/bin/python -m maglens.wardrobe import ~/Projects/maglens-hand-drawn/episodes/<期号>`（不带 `--data-dir`）。
  2. 确认没有别的会话在跑 `maglens.publish` 或 `sync.sh`（`ps aux | grep -E "maglens.publish|sync.sh"`），只有一个会话能同步。
  3. `deploy/sync.sh admin@<服务器IP>`，地址在本机的 `docs/PRIVATE.md`，从文件里读进变量用，不打印、不写进任何提交。日志写进 scratchpad，跑完看结尾是「完成。」，
     「电影衣橱 N 期（新同步 X 张图）」的数目对得上。
- **撤下一期**是删线上的东西：先问用户。同意后 `python -m maglens.wardrobe withdraw <期号>` 再同步，同步会删掉线上那一期。

## 想画手绘的时候

用户说要画手绘时才看工作区 `PIPELINE.md` 的那张表（`src/film_gen.py --prepare` 出清单 → agy 照 `AGY.md` 画 → `--post` 抠图切单品 → 导入）。
没有用户的话，不让 agy 跑。

## 更新这个 skill

以后流程或规矩变了，就改这几个文件：流程和规矩在本文件，yaml 字段在 `references/yaml.md`，去哪找图和考据在 `references/sourcing.md`。
网站的导入规则变了（新字段、新上限），同时改 `references/yaml.md` 和 ouatih yaml 开头的注释。
