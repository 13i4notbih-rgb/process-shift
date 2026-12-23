// Only local test pages. A separate GPU process on a sleeping macOS display can
// stop delivering animation frames and block Playwright's click stability check.
const { join } = require("node:path");

// Node prefers a node_modules folder in any parent directory over NODE_PATH.
// Load the pinned version explicitly so an unrelated install cannot replace it.
const pinned = name => require(process.env.NODE_PATH ? join(process.env.NODE_PATH, name) : name);

module.exports = () => pinned("playwright-core").chromium.launch({
  executablePath: process.env.PS_CHROMIUM_PATH,
  args: process.platform === "darwin" ? ["--in-process-gpu"] : [],
});
module.exports.pinned = pinned;
