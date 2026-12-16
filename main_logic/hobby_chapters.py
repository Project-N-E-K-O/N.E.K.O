"""Local sequel editions. These are original album art and fiction, never user-derived text."""

from . import hobby_postcards

# Each row continues one of the three original settings. Every instalment can
# also be read on its own, including when the reader has missed earlier days.
STORIES = (
    (
        ("薄荷窗台", "半个月亮的房东"),
        "外套洗好晾在阳台。猫忘了掏口袋，半枚月亮被洗得雪白，窗台上落了一层薄荷味的霜。",
        "楼下的蜗牛带着一件小小的毛衣来了。它用两根松针织了三晚，才织完第一只袖子。",
        ("猫替它把袖口卷了两折，给刚发芽的薄荷套上。", "猫量了量月亮，说，先织围巾吧，它没有胳膊。"),
        "天一亮，霜化成了露水。毛衣没用上，倒是两根松针在水里生了根。",
        "袖口里藏着一颗小小的月牙扣。",
    ),
    (
        ("贝壳阅览室", "雨声请开静音"),
        "图书馆添了一排贝壳。读者把耳朵贴上去，就能借走一个下过雨的下午。",
        "有只麻雀天天来，却只挑最安静的那一枚。猫伏在桌上听了好久，听见很轻的啄壳声。",
        ("她把贝壳搁到屋檐下，麻雀在那里陪着它，直到天亮。", "猫在借书卡上补了一栏，填上了预计孵化日。"),
        "贝壳里滚出一颗雨点。麻雀衔着它，飞去给新搭的巢安了一盏窗。",
        "书签是一根灰羽毛，尖端还有水。",
    ),
    (
        ("站台来信", "蒲公英补票处"),
        "春天，山顶车站收到一封很厚的信。猫一剪开信封，值班室里就下起白绒绒的雪。",
        "那是去年搭末班车出走的蒲公英。每一粒种子都写了地址，却没有谁记得回来的路。",
        ("猫把站台的灯一直开到风停，门口慢慢长出一条白色的小径。", "猫数完种子，认真给风开了一张团体票。"),
        "猫把信交给下一班列车。沿途每到一站，车窗外就添一小片春天。",
        "信封背面粘着一粒很困的种子。",
    ),
    (
        ("月光缝纫铺", "今天只补月亮"),
        "月亮在晾衣绳上挂破了一个角。猫抱着它走进小巷尽头的缝纫铺。",
        "裁缝是一只蜘蛛。它拿出一卷清晨结的线，量了一下，又拆掉窗边半张旧网。",
        ("补丁迎着光才能看见，像水面上将散未散的一圈涟漪。", "蜘蛛收了两只蚊子当工钱，还送她一张终身防蛾卡。"),
        "猫请它把缺口留着。夜里，一束细细的光从那里落下来，刚好照到她的针眼。",
        "纸缝里夹着一寸银线。",
    ),
    (
        ("屋檐下的唱片", "乌云试音中"),
        "图书馆的雨声唱片跳了针。无论从哪里放起，总有一滴雨落在同一口空锅里。",
        "猫拎来大大小小的杯子，挨个摆在屋檐下。那滴雨犹豫了一会儿，换了个音。",
        ("她趴在窗边，把这场慢吞吞的演奏听完，天已经晴了。", "隔壁的乌云探头问，明天还招打击乐手吗？"),
        "猫把空锅翻了过来。那滴雨安静地坐在锅底，第一次听见了风。",
        "唱片套上画着五只高矮不同的杯子。",
    ),
    (
        ("风的行李房", "禁止托运春天"),
        "山顶站的行李房里有一只发芽的皮箱。猫把锁打开，里面整整齐齐叠着四季的风。",
        "她刚取出最上面的一层，柜台上的旧车票就全飞走了，只有一张贴在她鼻尖。",
        ("票上的终点站早已改名。猫还是认得那条开满白花的路。", "风来认领皮箱，签收单刚递过去就被它吹跑了。"),
        "猫把皮箱靠在长椅旁。候车的人每坐下一位，箱子里就送出一点恰好的凉意。",
        "纸角盖着一枚歪歪的行李戳。",
    ),
    (
        ("口袋里的潮汐", "月亮忘关水"),
        "补好的月亮回到外套口袋，夜里开始涨潮。猫醒来时，床边漂着一只核桃壳小船。",
        "船上坐着楼下的蜗牛。它带了两片生菜，说想去看看窗台另一头的海。",
        ("猫用一把小勺划水。天亮前，她们听到花盆深处传来一声汽笛。", "蜗牛刚系好救生衣，猫打了个喷嚏，她们已经到了。"),
        "潮水退去，蜗牛在花盆里留下一道银线。月亮顺着它，慢慢爬回了天上。",
        "夹页折成了一艘很小的船。",
    ),
    (
        ("晴天归还处", "乌云的请假条"),
        "猫在图书馆门口放了一只木箱，方便大家在闭馆后归还借走的雨。",
        "第二天箱子里只有一张晒得暖乎乎的纸条。上面写着，今天想当一会儿白云。",
        ("猫把纸条夹进值班簿，搬一把椅子到门口，陪它晒太阳。", "猫给乌云批了假，还小声叮嘱它别在下班路上漏水。"),
        "傍晚木箱沉了。猫掀开盖子，里面装着整整一天的蓝天。",
        "纸条背面有一枚浅蓝色的指印。",
    ),
    (
        ("山顶的早班车", "乘客全睡着了"),
        "第一班车到站时，车上坐满睡着的花。猫收起检票钳，踮着脚从车厢里走过。",
        "最后一排的蒲公英醒着。它说自己值了一夜班，得等太阳来交接。",
        ("猫坐到它身边。远处第一扇窗亮起来时，蒲公英轻轻靠住了她。", "太阳迟到了三分钟。蒲公英坚持要让它在考勤簿上画个圆。"),
        "山那边忽然升起一只橘色气球。蒲公英当它是太阳，安心睡着了。",
        "车票上的日期被晨光晒淡了。",
    ),
)

ALBUMS = (
    (("环线夜航", "星星请换乘"), ("亮灯之前", "绕月一周", "末班环线")),
    (("玻璃花房", "绿萝抢了麦"), ("雨停在玻璃上", "叶尖的拍子", "推窗")),
    (("浅滩来信", "螃蟹横着唱"), ("退潮", "一行小脚印", "贝壳回信")),
    (("山顶观测站", "月亮眨了眼"), ("擦镜片", "失焦的晚霞", "窗外有颗星")),
    (("屋顶风铃", "谁碰了我的铃"), ("穿堂风", "隔壁的和弦", "一根旧线")),
    (("纸船航线", "船长是颗核桃"), ("折角", "水洼的远洋", "靠岸请轻声")),
    (("彗星回程票", "尾巴忘带了"), ("检票口", "长长的弧线", "明年这时候")),
    (("小巷晴报", "乌云下班啦"), ("晾衣绳", "被单的白浪", "太阳的气味")),
    (("海上日出", "太阳浮上来了"), ("熄灯", "橘色海平面", "渔船早安")),
)


# One tiny scene per cover design, in the same order as the original three
# records and ALBUMS. The story's style determines which ending is printed.
INSERTS = (
    ("唱片转到最后一圈，南极的小企鹅终于收到了那声晚安。", "企鹅回了个电话，说南极这会儿是白天，晚安先替她存进冰箱。"),
    ("尾音落在屋瓦上。猫把窗留了一条缝，等它慢慢滴完。", "楼上终于安静了。最后那一声咚，是猫把耳朵贴得太用力。"),
    ("邮船把最后一个音符交给灯塔。夜里，它在海面上一明一暗。", "邮船捎回一条咸鱼，尾巴上贴着邮票。猫舍不得拆信。"),
    ("末班环线绕过月背时，车窗里亮起了许多小小的家。", "车门开了，星星挤成一团。猫把北斗七星数了三次才肯关门。"),
    ("唱针停了，花房里的一滴水还在叶尖摇晃。", "绿萝抱着话筒睡着了。每一声呼噜，窗上就多一小片雾。"),
    ("海水退去，浅滩上剩下一行爪印。最后一枚里，月亮没有退潮。", "螃蟹把返场曲横着写在沙上。猫歪着头，跟着走了半里地。"),
    ("猫擦亮最后一片镜片，才发现那颗星一直贴在窗外等她。", "观测记录的最后一行写着，星星眨眼三次，猫回了四次，赢。"),
    ("风走后，屋顶的铃还轻轻碰了一下。那是它自己的声音。", "猫给风铃系了个静音结。风研究了半天，改吹口哨。"),
    ("纸船在水洼的尽头靠岸。船长把最干的一角留给了信。", "核桃船长宣布发现新大陆。猫只好又把脚从水洼里挪开。"),
    ("彗星把回程票夹在尾巴里，夜风一吹，整条街都看见了归期。", "检票员追着彗星跑了两条街，终于在尾巴尖上打了个孔。"),
    ("晾衣绳上最后一条白被单收进屋时，小巷里还有一点晴天。", "乌云下班前把雨拧干了。猫刚晾好的袜子又得加班。"),
    ("渔船关掉最后一盏灯，海面上慢慢浮起一枚橘色的唱片。", "海上的太阳刚露头，猫就按住唱针。再睡五分钟，从这里重播。"),
)


_EARLIER_CHAPTERS = len(ALBUMS)
STORIES += hobby_postcards.STORIES
ALBUMS += hobby_postcards.ALBUMS
INSERTS += hobby_postcards.INSERTS


def expression(index: int, playful: bool, ink: str, paper: str, sun: str) -> str:
    index %= _EARLIER_CHAPTERS
    # Ink strokes sit inside the same headphone silhouette as the first record.
    closed = "M204 343q19 24 36 0"
    bright = "M204 351q19-25 36 0"
    wink = "M235 333l-27 13 27 8"
    curious = (
        f'<circle cx="312" cy="343" r="15" fill="{ink}" stroke="none"/>'
        f'<circle cx="317" cy="337" r="5" fill="{paper}" stroke="none"/>'
    )
    if playful:
        eyes = (
            f'<path fill="none" d="{wink}"/>{curious}',
            f'<path fill="none" d="{bright}m53 0q19-25 36 0"/>',
            f'<g transform="translate(534 0) scale(-1 1)"><path fill="none" d="{wink}"/>{curious}</g>',
        )[index // 3]
        mouth = f'<path fill="{sun}" d="M248 378q19 10 38 0c-2 38-36 38-38 0Z"/>'
    else:
        eyes = (f'<path fill="none" d="{closed}m53 0q19 24 36 0"/>'
                if index < 6 else f'<path fill="none" d="{bright}m53 0q19-25 36 0"/>')
        mouth = '<path fill="none" d="M250 376q7 14 17 1 11 13 20-1"/>'
    return eyes + mouth


def print_detail(index: int, ink: str, sun: str, paper: str) -> str:
    if index % 3 == 0:
        # A conductor's enamel star, over the left earpiece.
        return (
            f'<path stroke="{ink}" stroke-width="6" fill="{paper}" '
            'd="M122 309l8 20 22 2-17 15 5 20-18-11-19 11 6-20-17-15 22-2Z"/>'
        )
    if index % 3 == 1:
        # Small flower stitched to the brim.
        return (
            f'<g transform="translate(345 270)" fill="{paper}" stroke="{ink}" stroke-width="4">'
            + "".join(f'<circle transform="rotate({n * 72})" cy="-17" r="11"/>' for n in range(5))
            + f'<circle r="10" fill="{sun}"/></g>'
        )
    return (
        f'<path fill="{paper}" stroke="{ink}" stroke-width="8" stroke-linejoin="round" '
        'd="M205 231l-15-56q75-63 152 0l-15 56q-59-23-122 0Z"/>'
        f'<path d="M201 210q63-24 131 0" fill="none" stroke="{ink}" stroke-width="7"/>'
        f'<circle cx="266" cy="173" r="12" fill="{sun}" stroke="{ink}" stroke-width="5"/>'
    )


# The three series revisit the night sky, the town and the coast. Paths use
# the same four inks as the first three records so colour feedback still acts
# on the whole composition, including the new art.
def backdrop(index, ink, mid, sky, sun, paper):
    if index >= _EARLIER_CHAPTERS:
        return hobby_postcards.backdrop(index - _EARLIER_CHAPTERS, ink, mid, sky, sun, paper)
    if index == 0:
        return (
            f'<path d="M40 317Q460 300 638 130M40 333Q460 316 638 146" fill="none" stroke="{mid}" stroke-width="7"/>'
            f'<g transform="rotate(-26 500 193)"><rect x="412" y="156" width="176" height="53" rx="18" fill="{sun}"/>'
            f'<path d="M430 176h138" stroke="{ink}" stroke-width="15" stroke-dasharray="20 9"/></g>'
        )
    if index == 1:
        return (
            f'<path fill="{mid}" d="M35 295L150 115l100 161 187-170 206 171v214H35Z"/>'
            f'<path fill="none" stroke="{sky}" stroke-width="7" d="M437 115v359m62-298v298m62-235v235M389 296h248"/>'
            f'<path fill="{sun}" d="M488 434q-65-57-22-119 49 31 22 119 31-83 120-86-12 80-120 86Z"/>'
        )
    if index == 2:
        return (
            f'<path fill="{mid}" d="M33 355Q437 261 647 342v141H33Z"/>'
            f'<path stroke="{paper}" stroke-width="5" fill="none" d="M33 388Q437 294 647 375"/>'
            f'<path fill="{paper}" d="M466 352h132v85H466Z"/><path fill="{sun}" d="M466 352l66 57 66-57Z"/>'
        )
    if index == 3:
        return (
            f'<path fill="{mid}" d="M44 475L422 271l217 162v51H44Z"/>'
            f'<path d="M444 333l55-95 60 96" fill="none" stroke="{sun}" stroke-width="8"/>'
            f'<path d="M423 270l159-106" stroke="{paper}" stroke-width="30"/>'
            f'<path d="M534 196l57-38" stroke="{mid}" stroke-width="46"/>'
        )
    if index == 4:
        return (
            f'<path d="M80 87h515M504 87v240" stroke="{sun}" stroke-width="5"/>'
            f'<path fill="{mid}" d="M432 220a72 72 0 0 1 144 0Z"/>'
            f'<circle cx="504" cy="237" r="10" fill="{ink}"/>'
            f'<path fill="{paper}" d="M496 316l60-15 26 107-60 15Z"/>'
        )
    if index == 5:
        return (
            f'<path fill="{mid}" d="M34 358q120-40 244 0t366 0v120H34Z"/>'
            f'<path fill="{paper}" d="M421 285l69 22 32-86 43 83 65-26-44 80H465Z"/>'
            f'<path fill="{sun}" d="M421 285l100 33 109-40-44 80H465Z"/>'
            f'<path d="M462 391h119m-82 20h99" stroke="{sky}" stroke-width="7"/>'
        )
    if index == 6:
        return (
            f'<path fill="{mid}" d="M64 99Q199 242 550 221 258 317 64 99Z"/>'
            f'<path fill="{paper}" d="M128 80Q233 216 533 200 280 258 128 80Z"/>'
            f'<circle cx="537" cy="215" r="41" fill="{sun}"/>'
        )
    if index == 7:
        return (
            f'<path fill="{mid}" d="M33 466V380L171 298l73 68 175-84 103 81 126-62v166Z"/>'
            f'<path fill="none" stroke="{sun}" stroke-width="6" d="M60 108Q360 204 638 108"/>'
            f'<path fill="{paper}" d="M446 152l110-23 26 116-110 23Z"/>'
            f'<path stroke="{ink}" stroke-width="8" d="M462 136v36m78-51v34"/>'
        )
    return (
        f'<circle fill="{sun}" cx="511" cy="244" r="63"/>'
        f'<path fill="{mid}" d="M32 254h616v210H32Z"/>'
        f'<path fill="none" stroke="{sky}" stroke-width="7" d="M424 277h170m-149 20h117m-81 20h61"/>'
        f'<path fill="{paper}" d="M483 380h115l-22 27h-69Zm41-8v-51l48 51Z"/>'
    )
