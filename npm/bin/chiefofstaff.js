#!/usr/bin/env node
"use strict";
// `npx chiefofstaff [args]`: runs Chief of Staff (from PyPI) through uv; see ../lib/launcher.js.

const launcher = require("../lib/launcher.js");

launcher.main(process.argv.slice(2)).catch((error) => {
  process.stderr.write(`${error && error.message ? error.message : error}\n`);
  process.exit(1);
});
