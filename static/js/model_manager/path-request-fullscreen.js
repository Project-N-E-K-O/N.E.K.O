const ModelPathHelper = {
    /** Canonicalize local/Workshop MMD paths like MMDCore.toRequestUrl so encoded legacy saves match raw catalog rows without aliasing literal %xx names. */
    canonicalMmdUrl(modelUrl) {
        if (typeof window !== 'undefined' && window.MMDCore && typeof window.MMDCore.toRequestUrl === 'function') {
            return window.MMDCore.toRequestUrl(modelUrl);
        }
        if (typeof modelUrl !== 'string') return '';
        const normalized = modelUrl.trim().replace(/\\/g, '/');
        if (!['/user_mmd/', '/static/mmd/', '/workshop/'].some(prefix => normalized.startsWith(prefix))) {
            return normalized;
        }
        let path = normalized;
        let suffix = '';
        if (!/\.(?:vmd|pmx|pmd)$/i.test(normalized)) {
            const match = normalized.match(/^(.*\.(?:vmd|pmx|pmd))([?#].*)$/is);
            if (match) [, path, suffix] = match;
        }
        return path.split('/').map(segment => encodeURIComponent(
            segment.replace(/(?:%[0-9a-f]{2})+/gi, encoded => {
                try { return decodeURIComponent(encoded); }
                catch (_) { return encoded; }
            })
        )).join('/') + suffix;
    },

    /** Match persisted raw paths before comparing encoded URLs or complete raw filenames. */
    findVrmOption(options, rawPath) {
        const target = String(rawPath || '').trim().replace(/\\/g, '/');
        if (!target) return null;
        const candidates = Array.from(options).filter(option => {
            if (!option.value) return false;
            const subType = option.getAttribute('data-sub-type');
            return !subType || subType === 'vrm';
        });
        const exact = candidates.find(option =>
            (option.getAttribute('data-path') || option.value) === target);
        if (exact) return exact;
        const encoded = candidates.find(option => option.value === target);
        if (encoded) return encoded;
        if (target.startsWith('/workshop/')) return null;
        const filename = target.split('/').pop();
        const matchesFilename = option => {
            let rawFilename = option.getAttribute('data-filename');
            if (!rawFilename) {
                const path = option.getAttribute('data-path');
                rawFilename = (path || option.value).split('/').pop();
                if (!path) {
                    try { rawFilename = decodeURIComponent(rawFilename); }
                    catch (_) { /* Preserve malformed legacy URL segments. */ }
                }
            }
            return rawFilename === filename;
        };
        const nonWorkshop = candidates.find(option =>
            !(option.getAttribute('data-path') || option.value).startsWith('/workshop/')
            && matchesFilename(option));
        return nonWorkshop || candidates.find(matchesFilename) || null;
    },

    /** Encode raw local/static MMD catalog paths per segment without decoding literal %xx sequences. */
    encodeRawMmdPath(modelUrl) {
        if (typeof modelUrl !== 'string') return '';
        const normalized = modelUrl.trim().replace(/\\/g, '/');
        if (!['/user_mmd/', '/static/mmd/', '/workshop/'].some(prefix => normalized.startsWith(prefix))) {
            return normalized;
        }
        return normalized.split('/').map(segment => encodeURIComponent(segment)).join('/');
    },

    /** Compute the canonical request-URL identity for an MMD catalog option. */
    canonicalMmdOptionUrl(optionPath) {
        if (typeof optionPath !== 'string') return '';
        const normalized = optionPath.trim().replace(/\\/g, '/');
        // Local/static MMD catalog rows store raw disk paths where %xx is literal,
        // while /workshop/ catalog rows already escape literal %xx as %25xx.
        if (normalized.startsWith('/workshop/')) {
            return this.canonicalMmdUrl(normalized);
        }
        return this.encodeRawMmdPath(normalized);
    },

    /** Match persisted MMD paths by exact value, canonical request URL, or non-Workshop filename segment. */
    findMmdOption(options, rawPath) {
        const target = String(rawPath || '').trim().replace(/\\/g, '/');
        if (!target) return null;
        const candidates = Array.from(options).filter(option => {
            if (!option.value) return false;
            const subType = option.getAttribute('data-sub-type');
            return !subType || subType === 'mmd';
        });
        const exact = candidates.find(option =>
            (option.getAttribute('data-path') || option.value) === target || option.value === target);
        if (exact) return exact;
        const targetCanonical = this.canonicalMmdUrl(target);
        if (targetCanonical) {
            const canonical = candidates.find(option =>
                this.canonicalMmdOptionUrl(option.getAttribute('data-path') || option.value) === targetCanonical);
            if (canonical) return canonical;
        }
        if (target.startsWith('/workshop/')) return null;
        const filename = target.split('/').pop();
        const matchesFilename = option => {
            const rawFilename = option.getAttribute('data-filename')
                || (option.getAttribute('data-path') || option.value).split('/').pop();
            return rawFilename === filename;
        };
        const nonWorkshop = candidates.find(option =>
            !(option.getAttribute('data-path') || option.value).startsWith('/workshop/')
            && matchesFilename(option));
        return nonWorkshop || candidates.find(matchesFilename) || null;
    },

    /** Get the original VRM stem, decoding a URL segment only when no filename is available. */
    getVrmModelName(modelPath, filename) {
        let name = filename;
        if (!name) {
            name = modelPath.split('/').pop();
            try {
                name = decodeURIComponent(name);
            } catch (_) {
                // Legacy paths may contain a literal, incomplete percent escape.
            }
        }
        return name.replace(/\.vrm$/i, '');
    },

    /**
     * 验证模型路径是否有效
     * 拒绝 undefined/null 字符串、空值、以及包含 'undefined'/'null' 的字符串
     * @param {*} path - 原始路径值
     * @returns {string} 验证后的字符串，无效时返回空字符串
     */
    validatePath(path) {
        if (path === undefined || path === null) return '';
        if (typeof path !== 'string') {
            path = String(path);
        }
        const trimmed = path.trim();
        if (trimmed === '') return '';
        if (trimmed === 'undefined' || trimmed === 'null') return '';
        if (trimmed.toLowerCase().includes('undefined') || trimmed.toLowerCase().includes('null')) return '';
        return trimmed;
    },

    /**
     * 从模型数据中提取有效的 VRM 路径
     * @param {Object} model - 模型数据对象
     * @returns {Object} { path: string, isValid: boolean, filename: string }
     */
    extractVrmPath(model) {
        if (!model || typeof model !== 'object') {
            return { path: '', isValid: false, filename: '' };
        }

        // 优先检查 url 字段
        let validPath = this.validatePath(model.url);
        if (validPath) {
            return { path: validPath, isValid: true, filename: model.filename || '' };
        }

        // 检查 path 字段
        validPath = this.validatePath(model.path);
        if (validPath) {
            return { path: validPath, isValid: true, filename: model.filename || '' };
        }

        // 如果都没有，但有 filename，根据 location 构建路径
        const validFilename = this.validatePath(model.filename);
        if (validFilename) {
            const builtPath = model.location === 'project'
                ? `/static/vrm/${validFilename}`
                : `/user_vrm/${validFilename}`;
            return { path: builtPath, isValid: true, filename: validFilename };
        }

        return { path: '', isValid: false, filename: '' };
    },

    /**
     * 标准化模型路径
     * 处理 Windows 反斜杠、/user_vrm/ 前缀和本地文件路径
     * @param {string} rawPath - 原始路径
     * @param {string} type - 类型：'model' 或 'animation'（默认 'model'）
     * @returns {string} 标准化后的路径
     */
    normalizeModelPath(rawPath, type = 'model') {
        const path = this.validatePath(rawPath);
        if (!path) return '';

        // 如果已经是 URL 格式 (http/https) 或 Web 绝对路径 (/)，直接返回
        if (path.startsWith('http') || path.startsWith('/')) {
            // 统一将 Windows 的反斜杠转换为正斜杠
            return path.replace(/\\/g, '/');
        }

        // 统一将 Windows 的反斜杠转换为正斜杠
        const normalizedPath = path.replace(/\\/g, '/');
        const filename = normalizedPath.split('/').pop();

        // 1. 优先检测是否是项目内置的 static 目录
        if (normalizedPath.includes('static/vrm')) {
            return type === 'animation'
                ? `/static/vrm/animation/${filename}`
                : `/static/vrm/${filename}`;
        }

        // 2. 检测其他可能的目录结构
        else if (normalizedPath.includes('models/vrm')) {
            return type === 'animation'
                ? `/models/vrm/animations/${filename}`
                : `/models/vrm/${filename}`;
        }

        // 3. 默认 Fallback：如果是只有文件名，或者无法识别路径，默认去 user_vrm 找
        return `/user_vrm/${type === 'animation' ? 'animation/' : ''}${filename}`;
    },

    /**
     * 将后端返回的相对路径或本地路径转换为前端可用的 URL（VRM 专用）
     * @param {string} path - 原始路径
     * @param {string} type - 类型：'animation' 或 'model'（默认 'animation'）
     * @returns {string} 转换后的 URL
     */
    vrmToUrl(path, type = 'animation') {
        return this.normalizeModelPath(path, type);
    }
};
/**
 * 模型文件接口（导入、删除）的报错文字：后端给稳定的 error_code 和 error_params，
 * 这里按代码取译文；没有代码或没有译文时用后端原文。
 */
const describeModelFileError = (data) => {
    const code = data?.error_code;
    const message = data?.error || '';
    if (typeof code !== 'string' || !code.startsWith('model_file_')) return message;
    return modelManagerText(`modelManager.fileError.${code.slice('model_file_'.length)}`, message, data.error_params || {});
};
/**
 * ===== 代码质量改进：API 请求标准化 =====
 *
 * RequestHelper: 统一处理所有网络请求，确保一致的错误处理和超时机制
 *
 * 改进原因：
 * - 之前使用原生 fetch() 导致错误处理不一致
 * - 缺少统一的超时机制
 * - 错误信息不够详细
 *
 * 功能：
 * - fetchJson(): 统一的 JSON API 请求方法
 *   - 自动超时处理（默认10秒）
 *   - 统一的错误处理和错误信息提取
 *   - 自动验证响应格式（确保是 JSON）
 *
 * 已替换的 fetch() 调用：
 * - getCharacterName() 中的 /api/config/page_config
 * - saveModelToCharacter() 中的 /api/characters 相关调用
 * - loadCurrentCharacterModel() 中的 /api/characters 相关调用
 * - loadCharacterLighting() 中的 /api/characters/
 * - checkVoiceModeStatus() 中的 /api/characters/catgirl/{name}/voice_mode_status
 * - loadUserModels() 中的 /api/live2d/user_models
 * - 删除模型功能中的 /api/live2d/model/{name} (DELETE)
 * - 表情映射相关中的 /api/live2d/emotion_mapping/{name}
 * - loadEmotionMappingForModel() 中的 /api/live2d/emotion_mapping/{name}
 * - 模型配置文件加载中的 modelJsonUrl
 * - 以及其他所有 JSON API 调用
 *
 * 注意：文件上传（FormData）的 fetch() 调用保留原样，因为需要特殊处理
 */
const RequestHelper = {
    /**
     * 统一的 JSON API 请求方法
     * @param {string} url - 请求 URL
     * @param {object} options - fetch 选项（method, headers, body 等）；send 换掉用来发请求的函数（写接口要带令牌的）
     * @param {number} timeout - 超时时间（毫秒），默认 10000
     * @returns {Promise<object>} 解析后的 JSON 数据
     * @throws {Error} 如果请求失败、超时或响应不是有效的 JSON
     */
    async fetchJson(url, { send = fetch, ...options } = {}, timeout = 10000) {
        const method = (options.method || 'GET').toUpperCase();
        const needsConfirmation = method === 'PUT' || method === 'DELETE';
        const controller = new AbortController();
        const id = setTimeout(() => controller.abort(), timeout);
        let response;

        try {
            response = await send(url, {
                ...options,
                signal: controller.signal
            });

            // 检查 HTTP 状态码
            if (!response.ok) {
                // 尝试读取错误响应体以获取详细错误信息
                let errorMessage = modelManagerText('modelManager.requestFailed',
                    `网络请求失败 (HTTP ${response.status})`, { status: response.status });
                try {
                    const errorData = await response.json();
                    if (errorData.error) {
                        errorMessage = describeModelFileError(errorData);
                        // 如果有错误类型和堆栈跟踪，也记录到控制台
                        if (errorData.error_type) {
                            console.error(`错误类型: ${errorData.error_type}`);
                        }
                        if (errorData.traceback && errorData.traceback.length > 0) {
                            console.error('错误堆栈:', errorData.traceback.join('\n'));
                        }
                    }
                } catch (parseError) {
                    if (parseError?.name === 'AbortError') throw parseError;
                    // 如果无法解析 JSON，使用默认错误消息
                    console.warn('无法解析错误响应:', parseError);
                }
                throw new Error(errorMessage);
            }

            // 检查内容类型，确保是 JSON
            const contentType = response.headers.get("content-type");
            if (!contentType || !contentType.includes("application/json")) {
                throw new Error(modelManagerText('modelManager.serverNotReturnedValidJSON', '服务器未返回有效的 JSON 数据'));
            }

            const data = await response.json();
            // 模型保存和删除以明确的 success 回执为准，空对象也无法确认结果。
            if (needsConfirmation && typeof data?.success !== 'boolean') {
                throw new Error(modelManagerText('modelManager.serverNotReturnedValidJSON', '服务器未返回有效的 JSON 数据'));
            }
            return data;
        } catch (error) {
            // 断线和响应解析失败也可能发生在服务端写入后。明确的 HTTP 错误仍按失败处理。
            const writeUnconfirmed = needsConfirmation && (!response || response.ok);
            if (error?.name === 'AbortError' || writeUnconfirmed) {
                const message = error?.name === 'AbortError'
                    ? modelManagerText('modelManager.requestTimedOut', '请求超时，请检查后端服务')
                    : error?.message || String(error);
                const failure = new Error(message, { cause: error });
                failure.writeUnconfirmed = writeUnconfirmed;
                throw failure;
            }
            throw error;
        } finally {
            // 收到响应头后，读取 JSON 响应体仍可能超时。
            clearTimeout(id);
        }
    }
};
// 全屏控制函数
const requestFullscreen = () => {
    const elem = document.documentElement;
    if (elem.requestFullscreen) {
        return elem.requestFullscreen();
    } else if (elem.webkitRequestFullscreen) {
        return elem.webkitRequestFullscreen();
    } else if (elem.mozRequestFullScreen) {
        return elem.mozRequestFullScreen();
    } else if (elem.msRequestFullscreen) {
        return elem.msRequestFullscreen();
    }
    return Promise.reject(new Error('Fullscreen not supported'));
};

const exitFullscreen = () => {
    if (document.exitFullscreen) {
        return document.exitFullscreen();
    } else if (document.webkitExitFullscreen) {
        return document.webkitExitFullscreen();
    } else if (document.mozCancelFullScreen) {
        return document.mozCancelFullScreen();
    } else if (document.msExitFullscreen) {
        return document.msExitFullscreen();
    }
    return Promise.reject(new Error('Exit fullscreen not supported'));
};

const isFullscreen = () => {
    return !!(document.fullscreenElement ||
        document.webkitFullscreenElement ||
        document.mozFullScreenElement ||
        document.msFullscreenElement);
};
