// The existing CI Node glob collects tests/unit/*.test.js. Keep these runtime
// suites on that entry so adding canvas checks does not need a second CI job.
require('../frontend/canvas_host_status.test.cjs');
require('../frontend/canvas_return_cat_display.test.cjs');
