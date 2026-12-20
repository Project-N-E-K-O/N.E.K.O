// 空相片：一张等她入镜的拍立得，顶替还没有的卡面。角色卡详情左边的大卡面、左栏还没选角色时的封面框在用。
// 她照原画（static/default/card_faces/YUI.png）的比例画：刘海、双马尾、蝴蝶结、发卡，闭着眼。
// 颜色全在 static/css/character_card_manager.css 的「空相片」一节，从样式库的变量调淡：晴窗是平涂，星辉是细线。
// 画在 119 宽的格子里，左右对称的零件只写左边一半，右边翻过去（FLIP）。
(function () {
    'use strict';

    const FLIP = ' transform="matrix(-1 0 0 1 119 0)"';
    const EAR = 'M24.6 42C24.6 27 29 12.6 35.4 4.2Q36.9 2.4 38.6 4C43.6 8.8 49 16 52.6 23.4C41.6 25.6 31.4 32.6 24.6 42Z';
    const EAR_INNER = 'M29.8 32.6C30.8 23.6 33.2 15.8 36.8 10.6C40.4 14 43.6 18.2 46 22.6C39.8 24.6 34.2 28 29.8 32.6Z';
    const TAIL = 'M20 41C10.4 50 5.6 64 3.6 80C2 94 -1 108 -8 124L-4 136L13 136C19.6 124 22.2 111 23.4 98C24.8 82 23.6 60 25 46Z';
    const SIDE_LOCK = 'M29.6 97.6C27.4 108 27.2 119 30.4 127.4C32.4 131.6 36.6 133 40.4 131.4C36.6 127.6 35.2 120.4 35.8 111.6C36.2 106.6 36.4 101.6 36 97.4Z';
    const FACE = 'M33.6 70C33.4 81 35.6 90.4 41.2 96.6C46.2 102 53 106.4 59.5 108C66 106.4 72.8 102 77.8 96.6C83.4 90.4 85.6 81 85.4 70C80 50 39 50 33.6 70Z';
    const HAIR = 'M16.6 82C14.2 65 16.4 46.6 26.2 34C34.4 23.6 46.4 18.8 59.5 18.8C72.6 18.8 84.6 23.6 92.8 34C102.6 46.6 104.8 65 102.4 82C101.8 89.6 98.6 96 92.8 98.2C87.6 100 81.6 98.6 76.8 95C80.4 95 83.4 93.8 85.4 91.4C82 91 79.4 89.4 77.8 87C81.6 86.6 84.6 84.6 85.8 81C86.6 73.4 81.4 65.2 72.8 59.6C73.6 66 72.8 72 70.6 77.2C68.8 76.6 67.4 76.6 66 77.6C64 76.6 61.6 76.6 59.6 77.8C57.4 76.6 55 76.6 53 77.4C51.8 76.6 50.6 76.6 49 77C46.4 72 45.2 66 45.8 59.6C37.2 65.2 32.4 73.4 33.2 81C34.4 84.6 37.4 86.6 41.2 87C39.6 89.4 37 91 33.6 91.4C35.6 93.8 38.6 95 42.2 95C37.4 98.6 31.4 100 26.2 98.2C20.4 96 17.2 89.6 16.6 82Z';
    const STRANDS = 'M59.8 20.4C57.4 34 56.8 54 59.6 76M52.6 22C47.4 34 45.2 46 46.2 58M67 22C72 34 73.8 46 72.6 58M40 27C31.4 38 26.8 54 27.4 74M79.6 27C88 38 92.2 54 91.8 74M24.6 60C23.2 74 25 86 30.6 94M94.6 60C96 74 94 86 88.6 94';
    const SHINE = 'M29.8 49.4C37.6 41.4 47.6 37.4 58 36.8M64.4 37C67.4 37.2 70.2 37.8 73 38.6';
    const BOW_WING = 'M21.4 41.4C16.4 33.6 9.6 30 2.8 31.4C1.4 37.6 3.4 45.4 8.4 50.6C13.8 50.2 18.6 46.6 21.4 41.4Z';
    const BOW_RIBBON = 'M20.6 42.6C13.6 48.6 8.4 57 6.6 66.4L12.4 64.6L16.2 70.4C19.8 61.6 22 52 22.2 43.4Z';
    const BOW_FOLD = 'M21.4 41.4C16 40 10 40 5.6 42';
    const NECK = 'M51.4 98L51.4 114C54 117.4 65 117.4 67.6 114L67.6 98Z';
    const DRESS = 'M9 133C12.6 122 24.4 115.8 42 113.4L59.5 119.4L77 113.4C94.6 115.8 106.4 122 110 133Z';
    const DRESS_FOLD = 'M12.6 130C16.6 122.6 27 118 41 116.2';
    const COLLAR = 'M57.6 118.6C52.4 112.8 45.4 110.8 40.2 112.4C38.8 117.6 39.4 124 42 129C48.2 128.6 54 125.2 57.6 121Z';
    const COLLAR_FOLD = 'M57 119.4C52.6 117.6 48 117.4 43.6 118.6';
    const EYE = 'M36.8 82.2C39 87.2 46.6 88 50.2 83.6';
    const LASHES = 'M36.8 82.2L34.6 81.2M38 84.5L35.9 84.9M40.2 86.2L38.8 87.8';
    const MOUTH = 'M56.4 97.2C57.8 99.2 61.2 99.2 62.6 97.2';

    const path = (name, d, extra) => `<path class="ep-${name}" d="${d}"${extra || ''}/>`;
    const pair = (name, d) => path(name, d) + path(name, d, FLIP);
    const dot = (name, x, y, r) => `<circle class="ep-${name}" cx="${x}" cy="${y}" r="${r}"/>`;
    const star = (name, x, y, r) => {
        const k = r * 0.17;
        return path(name, `M${x} ${y - r}Q${x + k} ${y - k} ${x + r} ${y}Q${x + k} ${y + k} ${x} ${y + r}Q${x - k} ${y + k} ${x - r} ${y}Q${x - k} ${y - k} ${x} ${y - r}Z`);
    };
    const rose = (x, y, r) => dot('rose', x, y, r)
        + path('rose-line', `M${x - r * 0.45} ${y + r * 0.1}C${x - r * 0.4} ${y - r * 0.6} ${x + r * 0.6} ${y - r * 0.5} ${x + r * 0.4} ${y + r * 0.15}C${x + r * 0.2} ${y + r * 0.6} ${x - r * 0.3} ${y + r * 0.4} ${x - r * 0.05} ${y - r * 0.02}`);

    // 从后往前一层层叠
    const HER = pair('hair-back', TAIL) + path('cloth', DRESS) + pair('fold', DRESS_FOLD) + path('neck', NECK) + pair('hair-back', SIDE_LOCK)
        + path('skin', FACE) + pair('hair', EAR) + pair('ear', EAR_INNER)
        + '<ellipse class="ep-blush" cx="40.4" cy="92" rx="5.4" ry="3"/><ellipse class="ep-blush" cx="78.6" cy="92" rx="5.4" ry="3"/>'
        + path('hair', HAIR) + path('strand', STRANDS) + path('shine', SHINE) + pair('eye', EYE) + pair('lash', LASHES) + path('mouth', MOUTH)
        + pair('bow', BOW_RIBBON) + pair('bow', BOW_WING) + pair('fold', BOW_FOLD) + dot('bow', 21.4, 42.4, 3) + dot('bow', 97.6, 42.4, 3)
        + rose(34.6, 45.4, 5) + rose(26.6, 50, 3.5) + rose(31.6, 54.4, 3.7)
        + '<g transform="translate(88.4 56.4) rotate(7)">'
        + path('clip', 'M-6.2 -4.6Q-5.8 -7.4 -3.6 -5.4Q0 -4.4 3.6 -5.4Q5.8 -7.4 6.2 -4.6L6.2 3.4Q6.2 5.4 4.2 5.4L-4.2 5.4Q-6.2 5.4 -6.2 3.4Z')
        + star('star', 0, 0, 2.9) + '</g>'
        + pair('bow', COLLAR) + pair('fold', COLLAR_FOLD) + dot('rose', 59.5, 119.6, 3.4);

    let serial = 0;

    // 相纸的中心就是整幅画的中心：粉色的影子和散星探在外面，不参与居中
    function createEmptyPhoto() {
        serial += 1;
        const id = 'ep' + serial;
        const photo = document.createElement('span');
        photo.className = 'empty-photo';
        photo.setAttribute('aria-hidden', 'true');
        photo.innerHTML = `<svg viewBox="0 11.5 168 172" fill="none" focusable="false">
            <defs>
                <linearGradient id="${id}-sky" x1="0" y1="0" x2="0" y2="1"><stop class="ep-sky-top" offset="0"/><stop class="ep-sky-mid" offset=".58"/><stop class="ep-sky-low" offset="1"/></linearGradient>
                <linearGradient id="${id}-hair" gradientUnits="userSpaceOnUse" x1="0" y1="4" x2="0" y2="130"><stop class="ep-hair-top" offset="0"/><stop class="ep-hair-low" offset="1"/></linearGradient>
                <clipPath id="${id}-window"><rect x="27" y="26" width="114" height="120" rx="6"/></clipPath>
            </defs>
            <g transform="rotate(-3.5 84 95.5)">
                <rect class="ep-shadow" x="21.4" y="20.6" width="132" height="157" rx="10"/>
                <rect class="ep-paper" x="18" y="17" width="132" height="157" rx="10"/>
                <rect x="27" y="26" width="114" height="120" rx="6" fill="url(#${id}-sky)"/>
                <g clip-path="url(#${id}-window)" style="--ep-hair: url(#${id}-hair)"><g transform="translate(27.6 30.4) scale(.945)">${HER}</g></g>
                ${star('star', 84, 160.4, 4.6)}${path('rule', 'M56 160.4H72M96 160.4H112')}
            </g>
            ${star('star', 157, 24, 6.4)}${star('star-far', 10, 148, 4.4)}${dot('star-far', 161, 41, 1.7)}
        </svg>`;
        return photo;
    }

    window.createEmptyPhoto = createEmptyPhoto;

    const cover = document.getElementById('character-card-cover-placeholder');
    if (cover) cover.prepend(createEmptyPhoto());
})();
