import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import '@xyflow/react/dist/style.css';
// 开发预览入口（npm run dev）：生产页面由模板先加载样式库（--nk-* 变量）和共享线描图标（window.NekoIcons），
// 聊天条的样式和图标都靠这两样，这里在 styles.css 之前补上
import '../../../static/css/neko-ui.css';
import '../../../static/avatar/avatar-ui-icons.js';
import './styles.css';

const rootElement = document.getElementById('root');

if (rootElement) {
  ReactDOM.createRoot(rootElement).render(
    <React.StrictMode>
      <App />
    </React.StrictMode>,
  );
}
