"""updatePageTexts must not wipe child elements of a [data-i18n] node.

Assigning textContent replaced the Steam Workshop agreement link on the
character card page with plain text.  These tests drive the real
updatePageTexts from static/i18n-i18next.js against a minimal DOM stand-in.
"""

import shutil
import textwrap
from pathlib import Path

import pytest

from tests.node_harness import run_node_script


PROJECT_ROOT = Path(__file__).resolve().parents[2]
I18N_PATH = PROJECT_ROOT / "static" / "i18n-i18next.js"
CARD_MANAGER_TEMPLATE = PROJECT_ROOT / "templates" / "character_card_manager.html"


def _slice_between(source: str, start_anchor: str, end_anchor: str, label: str) -> str:
    start = source.find(start_anchor)
    assert start >= 0, f"{label} start anchor is stale"
    end = source.find(end_anchor, start + len(start_anchor))
    assert end > start, f"{label} end anchor is stale"
    return source[start:end]


@pytest.fixture(scope="module")
def node_path():
    executable = shutil.which("node")
    if not executable:
        pytest.skip("node is required for browser runtime harnesses")
    return executable


@pytest.mark.unit
def test_workshop_agreement_link_is_a_child_of_its_data_i18n_node():
    template = CARD_MANAGER_TEMPLATE.read_text(encoding="utf-8")
    block = _slice_between(
        template,
        'data-i18n="steam.workshopAgreementText">',
        "</div>",
        "workshop agreement",
    )
    assert '<a href="https://steamcommunity.com/sharedfiles/workshoplegalagreement"' in block


@pytest.mark.unit
def test_update_page_texts_keeps_child_elements(node_path):
    source = I18N_PATH.read_text(encoding="utf-8")
    functions = _slice_between(
        source,
        "    /**\n     * Write a plain-text translation into a [data-i18n] element.",
        "    /**\n     * 更新 Live2D 动态文本",
        "setI18nPlainText/updatePageTexts",
    )
    harness = textwrap.dedent(
        r"""
        const assert = require('node:assert/strict');

        class TextNode {
          constructor(value) { this.nodeType = 3; this.nodeValue = value; }
          get textContent() { return this.nodeValue; }
        }
        class ElementNode {
          constructor(tagName, attrs = {}, childNodes = []) {
            this.nodeType = 1;
            this.tagName = tagName.toUpperCase();
            this.attrs = { ...attrs };
            this.childNodes = childNodes;
          }
          get children() { return this.childNodes.filter(node => node.nodeType === 1); }
          get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
          set textContent(value) { this.childNodes = [new TextNode(String(value))]; }
          hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name); }
          getAttribute(name) { return this.hasAttribute(name) ? this.attrs[name] : null; }
          setAttribute(name, value) { this.attrs[name] = String(value); }
        }

        const translations = {
          'steam.workshopAgreementText': 'By clicking "Upload" you agree to the Workshop Legal Agreement:',
          'memory.save': 'Save',
          'plain.key': 'Plain',
          'with.data.text': 'Shown',
          'with.outside.text': '<img src=x>.vmd already exists',
        };
        const i18next = {
          isInitialized: true,
          language: 'en',
          options: { debug: false },
          hasResourceBundle: () => true,
          t: key => (key in translations ? translations[key] : key),
        };
        const resolveProviderName = () => {};

        const link = new ElementNode('a', { href: 'https://steamcommunity.com/sharedfiles/workshoplegalagreement' }, [
          new TextNode('https://steamcommunity.com/sharedfiles/workshoplegalagreement'),
        ]);
        const agreement = new ElementNode('div', { 'data-i18n': 'steam.workshopAgreementText' }, [
          new TextNode('\n点击"上传"即表示您同意创意工坊法律协议：\n'),
          link,
          new TextNode('\n'),
        ]);
        const plain = new ElementNode('span', { 'data-i18n': 'plain.key' }, [new TextNode('原文')]);
        const empty = new ElementNode('span', { 'data-i18n': 'plain.key' }, []);
        const withDataText = new ElementNode('h2', { 'data-i18n': 'with.data.text', 'data-text': 'old' }, [
          new TextNode('old'),
        ]);
        // Text only inside a child element: unchanged previous behaviour.
        const wrapped = new ElementNode('button', { 'data-i18n': 'memory.save' }, [
          new TextNode('\n  '), new ElementNode('span', {}, [new TextNode('保存')]), new TextNode('\n'),
        ]);
        // A file name or raw error in the parameters is text, even when it looks like a tag.
        const outside = new ElementNode('span', { 'data-i18n': 'with.outside.text', 'data-i18n-plain': '' }, [
          new TextNode('old'),
        ]);
        const nodes = [agreement, plain, empty, withDataText, wrapped, outside];
        const document = {
          title: '',
          querySelectorAll: selector => (selector === '[data-i18n]' ? nodes : []),
          createElement: () => { throw new Error('html branch must not run'); },
        };

        __FUNCTIONS__

        updatePageTexts();

        assert.equal(agreement.children.length, 1, 'the link survives translation');
        assert.equal(agreement.children[0], link);
        assert.equal(link.attrs.href, 'https://steamcommunity.com/sharedfiles/workshoplegalagreement');
        assert.equal(link.textContent, 'https://steamcommunity.com/sharedfiles/workshoplegalagreement');
        assert.equal(
          agreement.childNodes[0].nodeValue,
          '\nBy clicking "Upload" you agree to the Workshop Legal Agreement:\n',
          'only the leading text node is translated, its surrounding whitespace kept',
        );
        assert.equal(agreement.childNodes[2].nodeValue, '\n');

        assert.equal(plain.textContent, 'Plain');
        assert.equal(plain.childNodes.length, 1);
        assert.equal(empty.textContent, 'Plain');
        assert.equal(withDataText.textContent, 'Shown');
        assert.equal(withDataText.getAttribute('data-text'), 'Shown');
        assert.equal(wrapped.textContent, 'Save');
        assert.equal(outside.textContent, '<img src=x>.vmd already exists');
        assert.equal(outside.children.length, 0);

        // Switching language again keeps the link and does not duplicate text.
        translations['steam.workshopAgreementText'] = '「アップロード」をクリックすると同意したものとみなされます：';
        updatePageTexts();
        assert.equal(agreement.children[0], link);
        assert.equal(agreement.childNodes.length, 3);
        assert.equal(agreement.childNodes[0].nodeValue, '\n「アップロード」をクリックすると同意したものとみなされます：\n');
        process.stdout.write('ok');
        """
    )
    harness = harness.replace("__FUNCTIONS__", functions)
    result = run_node_script(
        node_path,
        harness,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "ok"
