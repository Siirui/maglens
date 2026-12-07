# 考据和找图

## 目录
- 考据：去哪查、怎么派子 agent
- 海报：去哪找、哪些放
- 剧照：去哪找、怎么挑
- 下载和整理
- 子 agent 提示词模板

## 考据：去哪查

| 来源 | 适合查什么 |
|---|---|
| BAMF Style（bamfstyle.com） | 男装，一套一篇：从头到脚每件、品牌、哪场戏。先在站内搜片名，列出所有相关文章 |
| 服装设计师的采访 | The Art of Costume、W、IndieWire、Variety、The Hollywood Reporter、Vogue、Clothes on Film。女装和设计意图主要靠这些 |
| 转载 | Yahoo、MSN 常转载别家的文章：出处写原站，yaml 里用 `source_label` 标出（比如 `source_label: "IndieWire"`） |

做法：按角色或按主题派 web-fetch 子 agent，**放在同一条消息里并行跑**。每个子 agent 给 2–4 个具体网址，按下面的模板要它逐套报：
哪场戏、从头到脚的单品、每条出自哪个网址、哪些是作者猜的。回来以后：
- 有出处的单品写 `tier: confirmed`，加上 `source`；作者自己说是猜的，或者只是看照片推的，写 `tier: inferred`（网站上显示「推测」）。
- 剧照里新找到、网上没有考据的造型：只写照片里看得见的（颜色、版型、怎么穿），`source` 写那张剧照的页面，`source_label: "剧照"`。
- 用自己的话转述，不大段照抄原文。

## 海报：去哪找、哪些放

- **IMP Awards**（impawards.com）：美国正式海报最全，一部片一页，`<片名>.html`、`<片名>_ver2.html` … 每版一页，页面里有大图链接。
- **各地海报**：CineMaterial（标了国家）、MoviePosterDB、各语言维基百科的信息框（文件页给出 upload.wikimedia.org 的原图）、韩国 KOBIS、日本的电影杂志或官网（可以用 Wayback Machine 看旧官网）。
- **豆瓣**不让脚本下载，不绕：中文版海报列出来，请用户自己在浏览器里存。
- **放哪些**：
  - 人物和衣服看得清的；
  - 各地海报**设计明显不同**才放（只换了片名字体、或者是已有海报换了字的，都不放）；
  - 片中片海报（戏中戏的假海报）放进 `kind: in_film`，note 里说清楚是哪部戏；
  - 角色海报（大头照）不进图列表，只当人物卡的 `portrait`。
- **人物卡头像要大图**（用户 2026-12-06 说《痴迷》的头像不清楚）：电脑上人物卡约 380px 宽，2 倍屏要原图里这块有 760px 以上。
  先找角色海报；没有就找官方剧照的原图（Focus Features 这类片方的 `OBS_FP_…`、`MCDOBSE_UC…` 剧照常在 THR、Variety、
  Dread Central 的文章里，原图 3000px 上下），别用 IMDb 上 1000 来宽的截图。裁成 4:5，头顶留一点、下巴下面带上领口；
  电脑上只露中间偏上的 3:2（`object-position: 50% 18%`），手机上整张都看得到。
- 长边最好有 1000px 以上：700 多的图放大以后发糊（ouatih 的《Bounty Law》只有 716 宽）。

## 剧照：去哪找、怎么挑

| 来源 | 说明 |
|---|---|
| TMDB 电影页的 backdrops | `themoviedb.org/movie/<id>/images/backdrops`：官方剧照和宣传照，原图在 `image.tmdb.org/t/p/original/…`，可以直接下 |
| FILMGRAB（film-grab.com） | 一部片几十张蓝光截图，每张直接是图片链接 |
| screenmusings.org | 一部片几百张蓝光截图，最全；但会对脚本弹 Cloudflare 验证，**不绕**。需要时把编号列给用户，请用户在浏览器里存下来 |

挑图：
- 先列出这部片里每个角色**所有**的造型（考据结果 + 翻一遍截图），再给每套挑一张图：经典场景、全身或半身、光线清楚。
- **每套造型只在一张图上出现。** 加一张图之前，先写下它上面的人各穿哪套，和已有的图对一遍；重复的不放。
- 一张图上有两个人，两个人的造型都算在这张上。
- 「多样」比「多」重要：同一个人颜色、材质差不多的几套（比如好几件棕色皮夹克）只挑最有代表性的。
- 太暗、被东西挡住大半、只有脸的不放。

## 下载和整理

- 海报存 `assets/<期号>/posters/`，剧照存 `assets/<期号>/stills/`（都不进 git）。文件名短一点，看得出是哪张：`p1_duo.jpg`、`t_party.jpg`。
- 每张都要记下它所在的**页面**（不是图片直链），写进 yaml 的 `source`。
- 截图左右或上下的黑边可以裁掉，画面本身不改，水印也不去：
  ```python
  from PIL import Image; im = Image.open(src); im.crop((left, top, right, bottom)).save(dst, quality=95)
  ```
- 挑之前用 `scripts/sheet.py` 把候选拼成带编号的总览图，一页看几十张，比一张张打开快，也容易看出两张是不是同一套衣服。

## 子 agent 提示词模板

**考据（web-fetch，一个角色一个）**

> I need sourced facts about <角色>'s (<演员>) costumes in "<英文片名>" (<年份>), costume designer <服装设计>. Read:
> 1. <网址> 2. <网址> …
> For EVERY distinct outfit these pages mention, report:
> - Scene: where/when in the film, what the character is doing.
> - Garments head to toe: color, material, cut details (neckline, sleeve, length, fit, hem, heel height), brand only if named.
> - Which page states it (give the URL). Mark anything that is the page author's guess as such.
> - 1–2 short context facts (the designer's intent, a callback to a real person), paraphrased in your own words.
> Also say plainly which outfits have enough detail head to toe and which only have a partial description.
> Do not quote more than a few words verbatim. If a page fails to load, say so and do not guess.

**各地海报（general-purpose）**

> Find official regional (country-specific) theatrical posters for "<英文片名>" (<年份>). I need direct image URLs,
> not just pages. Target regions in priority order: <日本（日文片名）、台湾、香港、大陆、韩国、欧洲各国…>.
> Already have (skip these): <每张已有海报一句话描述>. A regional poster that is one of these with translated text
> is only useful if the layout or typography is clearly redone; say so.
> Good places: IMP Awards intl pages, MoviePosterDB, CineMaterial, local-language Wikipedia infoboxes
> (upload.wikimedia.org URLs), KOBIS, distributors' pages, the Wayback Machine.
> Do not download anything and do not run shell commands that write files. Only read pages.
> Report one entry per poster: region, a one-line description of the design and how it differs from the ones
> listed above, the direct image URL, pixel size if known, the page you found it on. Flag any you are unsure is
> official. Say which regions turned up nothing.
