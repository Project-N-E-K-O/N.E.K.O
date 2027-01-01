"""First printing of the studio's illustrated codas. Never edit the v1 sleeve.

Only a verified story can supply one of these plates. Freeze the plate at
the start of the drawing: later readings must not infer it from live choices.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .hobby_ledger import Work
    from .hobby_series import Link


# Exact catalogue identities, paired just as in the authored editions. A
# reprint can use either title. There is no lookup in prose or conversation.
_PLATES = {
    ("月亮的零钱", "今晚月薪到账"): "moon",
    ("薄荷窗台", "半个月亮的房东"): "knit",
    ("口袋里的潮汐", "月亮忘关水"): "walnut",
    ("银线地图", "慢车请靠叶边"): "map",
    ("月下乔迁", "连盆一起搬"): "window",
    ("雨的图书馆", "逾期的乌云"): "rain",
    ("贝壳阅览室", "雨声请开静音"): "feather",
    ("雨声索引", "雨点排错队"): "index",
    ("末班车的花", "乘客请勿发芽"): "train",
    ("站台来信", "蒲公英补票处"): "letter",
    ("山顶的早班车", "乘客全睡着了"): "balloon",
    ("空座的花", "请给花让座"): "butterfly",
    ("隧道里的站", "黑暗请下车"): "tunnel",
    ("风里的剪票声", "车站放飞啦"): "roof",
}
_BY_TITLE = {title: plate for titles, plate in _PLATES.items() for title in titles}
_ENDINGS = {
    "ticket": "小企鹅把最后一根枕木翻过来，背面印着一张回程票。剪下来的小圆孔，正好补上了星环。",
    "lodging": "小企鹅舍不得撕下第六颗星。它把箱子打开，那一晚，六户人家都来借宿。",
    "moon": "蜗牛把半枚月亮背上楼。等它爬到窗台，另一半已经从薄荷叶底下升起来了。",
    "knit": "蜗牛把没织完的袖子绕在脖子上。两根松针一碰，月牙扣咔哒一声，扣住了风。",
    "walnut": "核桃船回到花盆边，蜗牛没舍得下船。它把两片生菜插在船尾，等下一次涨潮。",
    "map": "蜗牛又绕了一小段。天亮时，银线在地图上打了个结，圈住一处刚好够午睡的阴凉。",
    "window": "到了新家，蜗牛把那扇圆天窗往下挪了挪。白瓷碗里又盛满了老地方的月光。",
    "rain": "铁盒还回来的那一滴雨，落在借书卡上。三颗爪印旁边，多了一枚小小的贝壳章。",
    "feather": "麻雀把一根灰羽毛留在贝壳旁。小雨点踮起脚，沿着羽毛爬上了屋檐。",
    "index": "鼹鼠沿着卡片上的小凹点往下摸。摸到最后一排，贝壳里那场毛毛雨醒了。",
    "train": "末班车又过了隧道。那张旧票上，蒲公英替每一粒回家的种子留了一个座位。",
    "letter": "列车开出山口，信封里最后一粒种子才睡醒。窗外的白色小径一直铺到它家。",
    "balloon": "橘色气球又来替太阳值班。蒲公英这回没睡，把第一缕晨光系到了它的尾巴上。",
    "butterfly": "黄蝴蝶把站票折成一把小伞。哪节车厢飘出种子，它就在哪一站下车。",
    "tunnel": "列车再进隧道，司机关掉了车灯。白蘑菇一朵接一朵撑开伞，照亮了整座小站。",
    "roof": "这回只有屋顶跟着种子飞走了。到了山脚，它轻轻一落，替等车的人搭了个雨棚。",
}
SUBJECTS = frozenset(_ENDINGS)


def subject(story: Work) -> str | None:
    """Read only the verified final printing and its frozen branch."""
    if story.kind != "journal" or not story.complete:
        return None
    source = story.source
    if source and source.version == 1 and source.title == "月台以南":
        return "lodging" if source.feedback == "redirect" else "ticket"
    return _BY_TITLE.get(story.title)


def ending(link: Link) -> str:
    return _ENDINGS.get(link.subject, "") if link.version == 1 else ""


_PAPER = "#fff6e3"
_PANEL = '<rect x="32" y="65" width="616" height="436" rx="20"/>'
_TITLE = '<text x="36" y="577"'
_END = "</g></svg>"


def render(content: str, stage: int, link: Link) -> str:
    """Reframe the verified sleeve as a postage stamp on the new illustration.

    Keep the cat, its expression, the title, music mark and entire B side.
    An unrecognised layout or a newer printing keeps its original SVG.
    """
    from .hobby_ledger import _ORNAMENTS, _PALETTES

    if (link.version != 1 or link.subject not in SUBJECTS or stage not in (1, 2, 3, 4)
            or link.motif not in (None, *_ORNAMENTS) or not content.endswith(_END)):
        return content
    header, frame, body = content.partition(_PANEL)
    picture, label, tail = body.partition(_TITLE if stage >= 3 else _END)
    if not frame or not label or _PANEL in picture:
        return content
    # The first study is in pencil. Use the actual inks of the chosen
    # printing thereafter, including a palette changed during this draft.
    palettes = _PALETTES.values() if stage >= 2 else (("#504943", "#928980", "#dbd5c8", "#eeebe0"),)
    inks = next((p for p in palettes if header.endswith(f'fill="{p[0]}">\n')), None)
    if not inks:
        return content
    top = []
    stamp = []
    for line in picture.splitlines(keepends=True):
        if line.startswith('<text x="39" y="46"') or any(line.endswith(f'd="{d}"/>\n') for d in _ORNAMENTS.values()):
            top.append(line)
        else:
            stamp.append(line)
    if not top:
        return content
    if link.subject in ("ticket", "lodging"):
        scene = _polar(link, stage, inks)
    elif link.subject in ("moon", "knit", "walnut", "map", "window"):
        scene = _balcony(link.subject, stage, inks)
    elif link.subject in ("rain", "feather", "index"):
        scene = _library(link.subject, stage, inks)
    else:
        scene = _station(link.subject, stage, inks)
    return "".join((
        header, frame, *top,
        '<g stroke-linecap="round" stroke-linejoin="round">', scene, '</g>\n',
        '<g transform="translate(507 84) scale(.19)">',
        f'<rect x="12" y="45" width="656" height="476" fill="{_PAPER}" '
        f'stroke="{_PAPER}" stroke-dasharray="21 19" stroke-width="19"/>',
        frame, *stamp, '</g>\n', label, tail,
    ))


def _stars(points, color):
    return "".join(
        f'<path transform="translate({x} {y}) scale({size})" fill="{color}" '
        'd="M0-12Q1-1 10 0Q1 1 0 12Q-1 1-10 0Q-1-1 0-12Z"/>'
        for x, y, size in points
    )


def _ticket(x, y, angle, inks, motif=None):
    from .hobby_ledger import _ORNAMENTS

    ink, mid, sky, sun = inks
    mark = (
        f'<path transform="translate(-252 -13) scale(.48)" d="{_ORNAMENTS[motif]}" '
        f'fill="none" stroke="{ink}" stroke-width="5"/>'
        if motif in _ORNAMENTS else
        f'<path fill="none" d="M2 9h46M2 18h30" stroke="{mid}" stroke-width="4"/>'
    )
    return (
        f'<g transform="translate({x} {y}) rotate({angle})">'
        f'<path fill="{sun}" stroke="{ink}" stroke-width="4" d="M-12-14H92v15a9 9 0 0 0 0 18v15H-12V19'
        'a9 9 0 0 0 0-18Z"/>'
        f'<path stroke="{ink}" stroke-width="2" stroke-dasharray="4 4" d="M60-12v44"/>'
        f'<circle cx="74" cy="10" r="6" fill="{ink}"/>{mark}</g>'
    )


def _polar(link, stage, inks):
    ink, mid, sky, sun = inks
    # The continuation follows the sleepers across the ice. The alternate
    # ending leaves the track, keeping all six seals on the travelling case.
    lodging = link.subject == "lodging"
    scene = [
        f'<circle cx="158" cy="182" r="76" fill="{sky}"/>',
        f'<ellipse cx="158" cy="182" rx="117" ry="18" transform="rotate(-23 158 182)" '
        f'fill="none" stroke="{sun}" stroke-width="6" stroke-dasharray="492 30 270"/>',
        f'<path d="M33 298l84-54 49 27 103-83 90 68 40-23 84 40 66-48 98 56v153H33Z" fill="{mid}"/>',
        f'<path fill="{sky}" d="M168 272l101-84-10 43-42 11zm231-39 84 40-44-6zm92 37 58-45 33 19-37-5Z"/>',
        f'<path fill="{sky}" d="M33 363q125-77 288-41t326-7v149H33Z"/>',
        f'<path fill="{_PAPER}" d="M33 376q175-32 298-8t316-11v121q0 22-22 22H55q-22 0-22-22Z"/>',
        f'<path d="M46 478Q358 302 595 309M156 487Q338 331 602 315" stroke="{ink}" fill="none" stroke-width="5"/>',
        f'<path d="M57 452l146 28M111 427l132 19M169 400l115 16M227 376l100 13M280 355l87 12'
        f'M334 338l76 10M388 326l59 7M452 316l46 8M509 310l36 8" stroke="{ink}" stroke-width="7"/>',
        f'<ellipse cx="349" cy="438" rx="129" ry="14" fill="{sky}"/>',
        # Scarf, wings and a knitted hat, cut in the sleeve's four inks.
        f'<path fill="{sun}" stroke="{ink}" stroke-width="4" d="M302 415q-53 14-24 24h54l-3-22'
        'm41 0-6 22h62q25-12-23-26Z"/>',
        f'<path fill="{ink}" d="M255 356q8-39 22-74c-8-121 142-124 153-23q0 29-9 43'
        'c36 75 20 125-65 125q-114 0-101-71Z"/>',
        f'<path fill="{_PAPER}" d="M325 292c-15-47 20-78 47-56q40-31 47 25c2 39-19 33 5 85'
        'q20 69-59 70-110-4-40-124Z"/>',
        f'<circle cx="360" cy="260" r="6"/><circle cx="401" cy="258" r="6"/>'
        f'<path fill="{sun}" d="M371 275q11-14 24-1l-13 11Z"/>',
        f'<path d="M310 312q-53-11-86 27l43 2-7 21q43-8 68-47Z" fill="{sun}" stroke="{ink}" stroke-width="5"/>',
        f'<path fill="{sun}" stroke="{ink}" stroke-width="5" d="M277 283q59 25 145 8l4 26q-67 18-151-6Z"/>',
        f'<g transform="rotate(-12 350 221)" fill="{sun}" stroke="{ink}" stroke-width="5">'
        '<path d="M278 221a75 63 0 1 1 150 0Z"/><circle cx="353" cy="151" r="19"/>'
        '<rect x="268" y="208" width="166" height="29" rx="14"/></g>',
    ]
    if stage >= 3:
        scene.extend((
            f'<path d="M277 225l145-30M294 303l2-10m24 17 1-12m25 13 2-9" stroke="{_PAPER}" stroke-width="5"/>',
            f'<path d="M349 266h-13m80-2h-8" stroke="{sky}" stroke-width="5"/>',
        ))
        if lodging:
            scene.extend((
                f'<g transform="translate(426 352) rotate(-8)" stroke="{ink}" stroke-width="5">',
                f'<path d="M39 2v-18h39V2" fill="none"/><rect width="121" height="84" rx="10" fill="{sun}"/>',
                _stars(((22 + 38 * col, 23 + 36 * row, 1.2) for col in range(3) for row in range(2)), ink),
                '</g>',
            ))
        else:
            scene.append(_ticket(382, 364, -18, inks, link.motif))
        scene.append(f'<path fill="{ink}" d="M281 323q32-12 98 26c47 39-71 37-95 2Z"/>')
    else:
        scene.append(f'<path fill="{ink}" d="M284 317q37 1 49 57c-1 39-54-10-57-33Z"/>')
    if stage == 4:
        scene.append(_stars([(68, 124, .8), (295, 128, 1), (460, 188, 1.4), (474, 110, .6),
                             (193, 284, .8), (604, 211, .85)], sun))
        if not lodging:
            scene.append(f'<circle cx="230" cy="168" r="10" fill="{sun}"/>')
    return "".join(scene)


def _seed(x, y, angle, scale, color):
    return (f'<path transform="translate({x} {y}) rotate({angle}) scale({scale})" fill="none" '
            f'stroke="{color}" stroke-width="4" d="M0 0v-48m-14-9 14 9 14-9m-14-5v14m-19 0h38"/>')


def _station(plate, stage, inks):
    ink, mid, sky, sun = inks
    scene = [
        f'<circle cx="390" cy="237" r="108" fill="{sun}"/>',
        f'<path d="M33 257 144 122l89 120 55-50 119 127 135-127 105 83v163H33Z" fill="{mid}"/>',
        f'<path d="M33 391l111-97 111 48 99-85 157 87 136-96v201H33Z" fill="{sky}"/>',
        f'<path d="M454 399V295a96 96 0 0 1 192 0v104Z" fill="{mid}"/>',
        f'<path d="M469 399V295a81 81 0 0 1 162 0v104Z" fill="{ink}"/>',
        # Three car-lengths of light rolling out of the tunnel.
        f'<g transform="rotate(-6 450 346)" stroke="{ink}" stroke-width="6">'
        f'<path d="M180 380v-33q0-68 66-68h319v101Z" fill="{_PAPER}"/>'
        f'<path fill="{sun}" d="M180 342h385v38H180Z"/>'
        f'<path d="M357 279v101m149-101v101" stroke-width="5"/>'
        + "".join(f'<rect x="{x}" y="296" width="30" height="30" rx="6" fill="{ink}"/>'
                  for x in (226, 274, 373, 419, 465, 521))
        + f'<path fill="{sky}" d="M179 352q30-39 40-6l-9 25h-31Z"/>'
        '<circle cx="289" cy="386" r="12"/><circle cx="461" cy="386" r="12"/></g>',
        f'<path d="M34 405l611-59" stroke="{ink}" stroke-width="9"/>',
        f'<path d="M33 423q159-64 360 3 100 29 254-20v70q0 24-24 24H57q-24 0-24-24Z" fill="{ink}"/>',
        f'<path d="M125 459q100-33 39-225m-20 182q-96-108-71-120 77 0 71 120m38-63q76-118 85-79'
        f'c8 18-28 59-85 79Z" stroke="{ink}" stroke-width="7" fill="{mid}"/>',
        f'<path d="M139 448q79-80 25-214" stroke="{sun}" stroke-width="6" fill="none"/>',
        "".join(_seed(164, 234, n * 18, (1.46, 1.24, 1.6)[n % 3], _PAPER)
                for n in range(20) if n not in (2, 3)),
        f'<circle cx="164" cy="234" r="18" fill="{sun}"/>',
    ]
    if stage >= 3:
        if plate == "letter":
            scene.append(
                f'<g transform="translate(302 388) rotate(12)" stroke="{ink}" stroke-width="5">'
                f'<rect width="121" height="72" rx="4" fill="{_PAPER}"/>'
                f'<path d="M0 0l61 50 60-50Z" fill="{sun}"/></g>'
            )
        elif plate == "balloon":
            scene.append(
                f'<path d="M387 216q34 24-17 60" stroke="{ink}" stroke-width="4" fill="none"/>'
                f'<path d="M387 210c-122-121 107-130 0 0l11 10h-22Z" fill="{sky}" stroke="{ink}" stroke-width="5"/>'
                f'<path d="M358 157q-3-13 12-23" stroke="{_PAPER}" stroke-width="7" fill="none"/>'
            )
        elif plate == "butterfly":
            scene.append(
                f'<path d="M343 179C226 183 298 81 343 179c34-127 117-46 0 0'
                f'c99 1 56 73 0 0-15 78-91 36 0 0Z" fill="{sun}" stroke="{ink}" stroke-width="6"/>'
            )
        elif plate == "tunnel":
            scene.append("".join(
                f'<g transform="translate({x} {y}) scale({scale})" stroke="{ink}" stroke-width="4">'
                f'<rect x="-9" y="-8" width="18" height="50" rx="8" fill="{sun}"/>'
                f'<path d="M-36 0q31-97 72 0Z" fill="{_PAPER}"/></g>'
                for x, y, scale in ((467, 443, .75), (577, 408, 1.35), (523, 425, 1))
            ))
        elif plate == "roof":
            scene.append(
                f'<g transform="translate(319 180) rotate(-14)" stroke="{ink}" stroke-width="5">'
                f'<path d="M-11 16V0h134v16L56 2Z" fill="{_PAPER}"/>'
                f'<path d="M-21 0l77-34 77 34Z" fill="{sky}"/></g>'
            )
        else:
            scene.append(_ticket(360, 428, 8, inks))
    if stage == 4:
        scene.extend(_seed(x, y, angle, scale, _PAPER) for x, y, angle, scale in (
            (208, 220, 41, 1.18), (264, 167, 27, .84), (417, 126, 60, .64), (445, 240, 29, .82),
        ))
        scene.append(_stars([(84, 128, .72), (480, 177, .86), (201, 462, .74), (256, 447, .43)], sun))
    return "".join(scene)


def _balcony(plate, stage, inks):
    ink, mid, sky, sun = inks
    scene = [
        f'<circle cx="157" cy="175" r="73" fill="{sun}"/>',
        f'<circle cx="188" cy="149" r="69" fill="{ink}"/>',
        f'<path d="M33 414V333l68-62 81 62v-23l65-47 87 47v65l92-67 36 26v-43l83-71 102 72v171H33Z" '
        f'fill="{mid}"/>',
        f'<path d="M33 409q168-22 332 9t282-13v73q0 22-22 22H55q-22 0-22-22Z" fill="{sky}"/>',
        # The landlady's mint branch runs from the pot up to the window.
        f'<path fill="{mid}" stroke="{ink}" stroke-width="5" d="M577 421q-64-133 28-156q20 89-42 129'
        'q-69-69-72-12 25 36 86 39Z"/>',
        f'<path fill="none" d="M574 426q-13-54 21-129m-36 103-52-17" stroke="{sky}" stroke-width="4"/>',
        f'<ellipse cx="307" cy="420" rx="190" ry="16" fill="{mid}"/>',
        # Shell, foot and two raised eyes, silhouetted against the rooftops.
        f'<path d="M118 410q26-22 98-62l130 5q24-10 22-52c-2-73 98-90 114-20'
        'q13 51-39 64c7 77-84 82-148 78Z" '
        f'fill="{_PAPER}" stroke="{ink}" stroke-width="7"/>',
        f'<path fill="none" stroke="{_PAPER}" stroke-width="7" d="M402 258l-6-60m53 67 25-50"/>',
        f'<g fill="{sun}" stroke="{ink}" stroke-width="5"><circle cx="396" cy="198" r="13"/>'
        '<circle cx="474" cy="215" r="13"/></g>',
        '<circle cx="416" cy="283" r="5"/><circle cx="459" cy="288" r="5"/>'
        f'<path d="M427 302q6 12 16 2" stroke="{ink}" stroke-width="5" fill="none"/>',
        f'<path d="M395 302h14m48 6h10" stroke="{sky}" stroke-width="6"/>',
        f'<path fill="{sun}" stroke="{ink}" stroke-width="7" d="M319 380q-82 18-125-21c-77-81 17-199 111-157'
        'c91 41 58 164-20 152-88-14-52-126 8-97q47 24 10 61"/>',
        f'<path d="M204 262q18-45 67-46" stroke="{_PAPER}" stroke-width="8" fill="none"/>',
    ]
    if stage >= 3:
        if plate == "walnut":
            scene.extend((
                f'<path d="M127 405q-81-30-63-74 36-3 68 65-16-76 25-89 35 41-30 98Z" '
                f'fill="{sky}" stroke="{ink}" stroke-width="5"/>',
                f'<path d="M88 392q176 44 412-8-31 88-208 88T88 392Z" fill="{mid}" stroke="{ink}" stroke-width="7"/>',
                f'<path d="M128 413q180 51 328-2M168 444q126 35 239-1" fill="none" stroke="{sun}" stroke-width="4"/>',
                f'<path d="M66 469q30 12 67 0m299 0q56 12 122 0" fill="none" stroke="{_PAPER}" stroke-width="6"/>',
            ))
        elif plate == "knit":
            scene.extend((
                f'<path d="M364 331q32 27 82 5l3 23q-44 27-91-3Z" fill="{sky}" stroke="{ink}" stroke-width="5"/>',
                f'<path stroke="{ink}" stroke-width="4" d="M374 341l-6 17m19-10-5 18m17-16-2 19m16-18v18"/>',
                f'<circle cx="430" cy="355" r="11" stroke="{ink}" stroke-width="4" fill="{sun}"/>',
            ))
        elif plate == "map":
            scene.append(f'<path d="M54 365C91 117 259 63 295 134s-165 65-125-5q36-63 183 5" '
                         f'fill="none" stroke="{_PAPER}" stroke-width="5" stroke-dasharray="4 11"/>')
        elif plate == "window":
            scene.extend((
                f'<circle cx="269" cy="282" r="54" fill="{ink}"/><circle cx="269" cy="282" r="46" fill="{sky}"/>',
                f'<path d="M222 282h94m-47-47v94" stroke="{ink}" stroke-width="7"/>',
                f'<path d="M480 432h94q-18 66-94 0Z" fill="{_PAPER}" stroke="{ink}" stroke-width="5"/>',
            ))
        else:
            scene.append(f'<path fill="{sun}" d="M72 342h22v27H72zm33 0h22v27h-22zm428-59h22v28h-22Z"/>')
    if stage == 4:
        scene.append(_stars([(66, 230, .7), (311, 165, .85), (356, 108, 1.25), (466, 143, .6)], _PAPER))
        if plate not in ("walnut", "window"):
            scene.append(f'<path d="M594 463q-113-48-276 0c-175 54-388-23-193-53" stroke="{_PAPER}" '
                         'stroke-width="5" fill="none"/>')
    return "".join(scene)


def _library(plate, stage, inks):
    ink, mid, sky, sun = inks
    rain = "".join(f"M{x} {103 + (i * 43) % 68}l-19 46" for i, x in enumerate(range(92, 503, 47)))
    scene = [
        f'<path d="{rain}" stroke="{mid}" stroke-width="6"/>',
        f'<path d="M33 413q105-102 279-50t335-38v151q0 24-24 24H57q-24 0-24-24Z" fill="{mid}"/>',
        f'<ellipse cx="346" cy="433" rx="252" ry="33" fill="{ink}"/>',
        # A rain tin opens like a book. Its two leaves share a brass hinge.
        f'<path d="M105 366l106-53 132 29 152-45 92 80v44l-241 39-241-48Z" fill="{sun}" '
        f'stroke="{ink}" stroke-width="7"/>',
        f'<path d="M105 366l122-55 116 31 152-45 92 80-241 49Z" fill="{_PAPER}" '
        f'stroke="{ink}" stroke-width="6"/>',
        f'<path d="M113 390l230 51 236-44M345 424v29" fill="none" stroke="{ink}" stroke-width="4"/>',
        # The scalloped fan is a single shell with hand-drawn radial ribs.
        f'<g transform="rotate(-12 276 367)" stroke="{ink}" stroke-width="6">'
        f'<path fill="{sky}" d="M245 372Q112 303 102 264q-7-22 15-31-13-52 39-54 0-43 48-39'
        'q16-47 67-23 37-28 69 16 43-4 45 38 49-5 44 45 19 4 10 39-19 49-143 116Z"/>'
        f'<path fill="none" stroke="{_PAPER}" stroke-width="9" d="M126 241q55 66 131 109'
        'M165 185q36 78 95 159M213 147l55 198M273 127v218M335 142l-53 204'
        'M377 179q-25 86-90 172M417 228q-62 82-126 126"/>'
        f'<path d="M221 379q44-86 102-3Z" fill="{sun}"/></g>',
        f'<path d="M452 213q-15 50-43 83c-42 109 118 114 91 7Z" fill="{sky}" '
        f'stroke="{ink}" stroke-width="7"/>',
        f'<path d="M431 293q-18 19-11 38" fill="none" stroke="{_PAPER}" stroke-width="8"/>',
        '<circle cx="448" cy="322" r="5"/><circle cx="481" cy="318" r="5"/>'
        f'<path d="M458 335q7 9 14-2" fill="none" stroke="{ink}" stroke-width="4"/>',
    ]
    if stage >= 3:
        if plate == "feather":
            scene.append(
                f'<path d="M466 380q83-17 92-57l11-58q-42 0-56 44l-1 22-9-12Z" fill="{_PAPER}" '
                f'stroke="{ink}" stroke-width="5"/><path d="M455 391q58-32 96-98" stroke="{ink}" stroke-width="4"/>'
            )
        elif plate == "index":
            scene.append(
                f'<g transform="translate(87 368) rotate(-16)"><rect width="133" height="84" rx="6" '
                f'stroke="{ink}" stroke-width="5" fill="{_PAPER}"/>'
                + "".join(f'<circle cx="{14 + i * 17}" cy="{16 + j * 17}" r="{3 + j}"/>'
                          for j in range(4) for i in range(7 - j)) + '</g>'
            )
        else:
            scene.append(
                f'<g transform="translate(116 374) rotate(-12)"><rect width="163" height="72" rx="6" '
                f'stroke="{ink}" stroke-width="5" fill="{_PAPER}"/>'
                + "".join(f'<path d="M{x} 47q0-28 21 0q3 10-21 0Zm0-18v-4m10 0v-4m10 8v-4" '
                          f'stroke="{mid}" fill="{mid}" stroke-width="6"/>' for x in (12, 56, 100))
                + f'<path d="M140 49q-28-37 0-24 27-12 0 24Z" fill="{sun}" stroke="{ink}" stroke-width="3"/>'
                + '</g>'
            )
    if stage == 4:
        scene.append(
            f'<path d="M547 231q-59-25-92-3m109 17q-31-19-68-11" fill="none" stroke="{sky}" stroke-width="4"/>'
            f'<g transform="translate(596 249) rotate(-13)" fill="{sun}"><ellipse rx="15" ry="10"/>'
            f'<path d="M8 0v-49l-49 8v38h6v-26l37-6V0Z"/><ellipse cx="-47" cy="-4" rx="14" ry="10"/></g>'
        )
        scene.append(_stars([(82, 340, .85), (495, 139, .65), (588, 329, 1), (375, 289, 1.2)], sun))
    return "".join(scene)
