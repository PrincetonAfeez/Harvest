/* Broken-state handling for htmx polling.
 *
 * Without this, a 5xx on the 4s job-poll is swallowed by htmx: the panel keeps
 * showing stale data forever and the user is never told. Surface it instead, and
 * recover automatically when the next poll succeeds.
 */
(function () {
  "use strict";

  var banner = function () { return document.getElementById("connection-error"); };
  var consecutiveFailures = 0;

  function show() {
    var el = banner();
    if (el) { el.hidden = false; }
  }

  function hide() {
    var el = banner();
    if (el) { el.hidden = true; }
  }

  // Server returned a non-2xx (4xx/5xx).
  document.body.addEventListener("htmx:responseError", function (event) {
    consecutiveFailures += 1;
    show();
    // A session that expired mid-poll should send the user to login rather than
    // leaving them staring at a dead dashboard.
    if (event.detail.xhr && (event.detail.xhr.status === 401 || event.detail.xhr.status === 403)) {
      window.location.href = "/accounts/login/?next=" + encodeURIComponent(window.location.pathname);
    }
  });

  // Network is down / request never reached the server.
  document.body.addEventListener("htmx:sendError", function () {
    consecutiveFailures += 1;
    show();
  });

  document.body.addEventListener("htmx:timeout", function () {
    consecutiveFailures += 1;
    show();
  });

  // Any successful exchange clears the degraded state.
  document.body.addEventListener("htmx:afterOnLoad", function (event) {
    if (event.detail.xhr && event.detail.xhr.status >= 200 && event.detail.xhr.status < 300) {
      consecutiveFailures = 0;
      hide();
    }
  });

  // Swap failures (bad target/markup) are bugs, not outages — make them loud in
  // the console rather than a silent no-op.
  document.body.addEventListener("htmx:swapError", function (event) {
    console.error("htmx swap failed", event.detail);
    show();
  });
})();
