const { handle } = require("./lib/handler");
const store = require("./lib/store");

// Lambda-compatible format: Blobs must be connected from the event (see lib/store.js).
exports.handler = async (event) => {
  store.connectBlobs(event);
  return handle(event);
};
