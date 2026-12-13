export const SITE_ORIGIN = 'https://project-neko.online'

export const LOCALES = /** @type {const} */ ([
  {
    key: 'en',
    prefix: '',
    hreflang: 'en',
    htmlLang: 'en-US',
    ogLocale: 'en_US',
    hasHome: true,
    docsLabel: 'N.E.K.O. Docs',
  },
  {
    key: 'zh-CN',
    prefix: '/zh-CN',
    hreflang: 'zh-CN',
    htmlLang: 'zh-CN',
    ogLocale: 'zh_CN',
    hasHome: true,
    docsLabel: 'N.E.K.O. 文档',
  },
  {
    key: 'ja',
    prefix: '/ja',
    hreflang: 'ja',
    htmlLang: 'ja',
    ogLocale: 'ja_JP',
    hasHome: true,
    docsLabel: 'N.E.K.O. ドキュメント',
  },
  {
    key: 'ko',
    prefix: '/ko',
    hreflang: 'ko',
    htmlLang: 'ko',
    ogLocale: 'ko_KR',
    docsLabel: 'N.E.K.O. 문서',
    hasHome: false,
  },
  {
    key: 'ru',
    prefix: '/ru',
    hreflang: 'ru',
    htmlLang: 'ru',
    ogLocale: 'ru_RU',
    docsLabel: 'Документация N.E.K.O.',
    hasHome: false,
  },
])

export const LOCALE_HOME_PATHS = new Set(
  LOCALES.filter(({ hasHome }) => hasHome)
    .map(({ prefix }) => (prefix ? `${prefix}/` : '/')),
)
