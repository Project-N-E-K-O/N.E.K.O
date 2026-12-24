// The standalone design page installs its in-memory provider immediately
// after this script. It needs neither the desktop bridge nor the window UI.
import { init as initSettingsStore } from '../src/settings/app-settings-store';
import { init as initDesktopKeys } from '../src/settings/app-settings-desktop-keys';

initSettingsStore();
initDesktopKeys();
