// Defence in depth for the ESP-Mosaico update page (spike S7). Not a substitute for the manifest.
//
// esp-web-tools 10.5.2 (dist/flash.js) assigns the esptool-js loader to window.esploader before
// it does anything else, and its only whole-chip erase is `await esploader.eraseFlash()`, reached
// from the "Erase device" checkbox (starts unticked) or the "Erase User Data" button. A whole-chip
// erase would wipe Vibe Mode, the recovery firmware at 0x20000. This page never wants one, so
// the loader is given an own eraseFlash that rejects, and the property cannot be put back.
// An erase request then ends in an error in the dialog before anything is written.
//
// Load this as a classic script BEFORE the installer module. Its behaviour is tested by
// test_manifest.py (node); it has not been exercised in a browser against a board.
(function () {
  "use strict";
  var current;
  function refuse() {
    return Promise.reject(new Error(
      "Blocked by the mosaico-assist page: this page never erases the chip " +
      "(it would remove Vibe Mode). Leave 'Erase device' unticked."));
  }
  Object.defineProperty(window, "esploader", {
    configurable: false,
    enumerable: true,
    get: function () { return current; },
    set: function (loader) {
      current = loader;
      if (loader && typeof loader === "object") {
        Object.defineProperty(loader, "eraseFlash", {
          value: refuse, writable: false, configurable: false, enumerable: false,
        });
      }
    },
  });
})();
