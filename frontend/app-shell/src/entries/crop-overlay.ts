import { init as initCrop } from '../media/app-crop.js';

// The desktop screenshot overlay is a standalone data: page. Its inline bridge
// expects window.appCrop synchronously, without a host registry or init.js.
initCrop();
