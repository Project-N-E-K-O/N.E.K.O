(function () {
    'use strict';

    const opening = {
        actor: { x: .486, y: .329, k: 1.42 },
        bar: null,
        card: { x: .711, y: .145 }
    };
    const greeting = { bar: { x: .611, y: .749 } };
    // Reserve the larger manager's 1240px from the first Settings tab
    // through the 1200px editor. Keep the toolbar on the inner side.
    const margin = () => Math.min(.275, Math.max(.07, .5 - 620 / (window.innerWidth || 1920)));
    const editor = {
        get actor() { return { x: 1 - .47 * margin(), y: .326, k: 3.75 * margin() }; },
        get card() { return { x: .5 * margin(), y: .201 }; }
    };
    // Both answers also run when the player declined to open the editor.
    const showingCard = () => window.document?.getElementById('yui15-guide')?.hasAttribute('data-card-window');
    const story = {
        get actor() { return showingCard() ? editor.actor : opening.actor; },
        get card() { return showingCard() ? editor.card : opening.card; }
    };
    window.Yui15Layouts[10] = {
        base: opening,
        steps: {
            intro: greeting,
            character: editor, card: editor,
            select: editor, edit: editor, sugar: editor, drag: editor, bite: editor,
            placement: editor, unchanged: editor, returnHome: editor,
            unavailable: story, choice: story, repair: editor, leave: editor, outro: story
        },
        lines: { 1004: greeting, 1006: story, 1005: story, 1001: story, 1002: story, 1003: story }
    };
})();
