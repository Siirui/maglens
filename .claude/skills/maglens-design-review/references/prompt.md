# 设计 review 子 agent 的提示词模板

把 `<…>` 都换成这次的内容再整段发出去（英文提示词是上一轮用过、效果好的；报告要它用中文写）。
不适用的行整行删掉。`<SCRATCH>` 是本会话 scratchpad 的绝对路径。

---

You are doing a DESIGN review (not a code review) of <范围，比如：the "电影衣橱" (film wardrobe) channel> of MagLens, a private web
app where Chinese readers read Japanese fashion magazines with translations. <一两句说明这几页是做什么的、读者怎么用，比如：Each wardrobe
issue covers one film: the film and its characters, then their outfits on real posters and stills, with numbered pins on each
picture. Clicking a pin shows that garment in a panel beside the picture, with a "今天怎么穿" box (how to wear it today).>
The owner wants a fresh eye on what could be better overall, and on which details could improve. Judge it as a demanding product
designer would (the standard of Stripe, Linear or Airbnb), but within this product's own style rules below.

## What to look at
- Local preview (already running; do NOT restart, kill, or start servers): <预览地址，比如 http://127.0.0.1:8766/>
  - <要看的页面，每个一行，带完整网址和一句说明>
  - Also glance at how a reader gets there (top nav, the shelf at #/), only to judge the entry points.
- The local preview may show admin-only bits; readers never see `.admin-only` elements, so ignore those.
- Code, read-only, for context: ~/Projects/maglens/web/app.js (<相关段落，比如 the section starting near "film wardrobe">),
  web/style.css (<相关段落，比如 rules after "/* quiet editorial reading view (#wardrobe) */">), web/index.html.
  Project rules: ~/Projects/maglens/CLAUDE.md (section 写代码的规矩).

## The product's own design rules (judge against these, don't propose breaking them)
- 大道至简，能藏就藏，少加选项: simple, hide what can be hidden, few options.
- Shelf, login and brand use a street style: thick black borders, hard offset shadows, yellow/red/blue (`--yellow` `--red`
  `--blue`), stickers, katakana マグレンズ. Reading pages themselves stay quiet, with style only as accents on buttons, page
  numbers and titles. <这几页在两者之间的位置，比如：The wardrobe sits between: editorial, with street accents.>
- Colors only from `:root` variables in style.css; dark mode must work. Fonts are self-hosted (readers are in mainland China;
  no Google Fonts or CDNs, no third-party scripts).
- Phones are first-class: check 375px (iPhone) and 360px (Android) widths, including `100dvh`, safe areas and the WeChat
  in-app browser. <这几页的宽屏和窄屏布局，比如：Wide screens: rail of thumbnails | picture | panel; the rail runs across the top
  below 1200px; one column at 960px and below.>
- UI copy is Simplified Chinese, short and direct. The logo is final; don't critique it.

## Recent changes (verify they landed well, then look beyond them)
<这次改了什么，用户最近的意见，一条一行>

## Already decided (don't raise these again)
<用户定过的、上一轮故意没改的，每条带一句原因；没有就删掉这一节>

## Method
Work through the live page first, not the code:
1. **Flow.** As a first-time reader: arrive through the entry point, understand what the page is about, then use it. Try every
   way of moving: <这几页的每种操作，比如 rail thumbnails, ‹ › buttons, swipes, arrow keys, pins, garment tiles, person tabs,
   the buttons on character cards, the lightbox and closing it, source links>. Note friction, dead ends, unclear affordances,
   and anything that makes the reader scroll back and forth.
2. **Responsiveness.** 1440×900 light, 1280×800 dark, 1100×800, 1024×768, 768×1024 (tablet portrait, touch), 375×812 (touch,
   deviceScaleFactor 2) and 360×780 dark (touch). No sideways overflow, no overlap, sensible proportions, both tall and wide
   pictures if the page has them. Resize across the layout breakpoints too.
3. **Visual polish.** Alignment, spacing rhythm, type hierarchy and legibility (Chinese text especially: CJK fallback weight,
   size, grey-on-grey), color use and contrast in both schemes, image quality and cropping, consistency between sections, and
   whether the street accents feel coherent or noisy.
4. **Accessibility basics.** Tab order and visible focus; where focus goes after a click redraws part of the page; Enter/Space
   on custom controls; focus kept inside an open lightbox and handed back on close; touch targets (44px on phones, 24px
   minimum elsewhere); alt text; contrast of small grey text; reduced motion.
5. **Robustness.** Empty, loading and error states you can reach without changing data (a bad slug or id in the URL), long
   labels, pictures still loading, window resizes.
6. **Content.** Is the Chinese copy clear, consistent and in the product's voice (labels, hints, captions, counts, units)?
   Do the same things get counted and named the same way everywhere?

Tooling: Python Playwright is installed; run scripts with `~/Projects/maglens/.venv/bin/python`. <页面上能直接调用的函数和要点，比如：
`wardrobeShowPoster(i)` shows picture i; click `.w-pin[data-wpin="N"]` to pick a pin; the page scrolls inside `#wardrobe`, not
the window. An example script that drives this page: ~/Projects/maglens/.claude/skills/wardrobe-episode/scripts/shots.py.>
Use `has_touch=True, is_mobile=True` for phone sizes. Save all your scripts and screenshots under <SCRATCH>/design_review/
(create it). Look at screenshots with the Read tool, and look at every screenshot you cite.

Hard limits: do not edit any file in ~/Projects/maglens or ~/Projects/maglens-hand-drawn. Do not run git commands that change
anything, `maglens.publish`, `deploy/sync.sh`, or anything against the live site (maglens.net). Do not restart or kill the
servers on 8765/8766.

## Report (your final message is all I get; write it in Chinese)
1. **整体判断** (3–5 sentences): what works well and should be kept, and the overall impression.
2. **最值得做的 5 件事**: the five changes that would improve the experience most, ranked, each with why it matters to a reader.
3. **问题清单**: at most 25 items, grouped as [Blocker] / [High] / [Medium] / [Nit]. Each item gives:
   - where: page, viewport, element;
   - what's wrong and its effect on a reader, then a brief suggested direction;
   - the screenshot path that shows it.
   Mark anything you're unsure of as 不确定. Don't pad: if something is fine, say so in 整体判断 rather than inventing issues.
4. **没看到 / 没法验证的**: anything you couldn't check (e.g. the real WeChat browser, a real iPhone).
