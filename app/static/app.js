/* Learn Aura: small progressive enhancements. Everything works without JavaScript
   except the confirmation dialog and live counts. No inline scripts (see the CSP header). */
(function () {
  "use strict";

  document.querySelectorAll("dialog.flash[open]").forEach(function (dialog) {
    if (typeof dialog.showModal === "function") {
      dialog.close();
      dialog.showModal();
    }
  });

  // Ask before dangerous actions:  <button data-confirm="Are you sure?">
  document.addEventListener("click", function (event) {
    var el = event.target.closest("[data-confirm]");
    if (el && !window.confirm(el.getAttribute("data-confirm"))) { event.preventDefault(); }
    if (event.target.closest("[data-print]")) { window.print(); }
  });

  // Submit a filter form as soon as its select changes:  <select data-autosubmit>
  document.querySelectorAll("[data-autosubmit]").forEach(function (select) {
    select.addEventListener("change", function () { select.form.submit(); });
  });

  // Attendance marking screen: "mark all present" and live totals.
  var form = document.getElementById("marks-form");
  if (form) {
    function updateCounts() {
      var counts = { present: 0, late: 0, absent: 0 }, total = 0;
      form.querySelectorAll("tbody tr").forEach(function (row) {
        if (!row.querySelector("input[type=radio]")) { return; }
        total += 1;
        var chosen = row.querySelector("input[type=radio]:checked");
        if (chosen) { counts[chosen.value] += 1; }
      });
      ["present", "late", "absent"].forEach(function (key) {
        document.getElementById("c-" + key).textContent = counts[key];
      });
      document.getElementById("c-blank").textContent = total - counts.present - counts.late - counts.absent;
    }

    var allPresent = document.getElementById("all-present");
    if (allPresent) {
      allPresent.addEventListener("click", function () {
        form.querySelectorAll("input[type=radio][value=present]:not(:disabled)")
          .forEach(function (radio) { radio.checked = true; });
        updateCounts();
      });
    }
    form.addEventListener("change", updateCounts);
    updateCounts();
  }

  // Send short playback deltas so staff can see lesson progress without recording video.
  var player = document.querySelector(".lesson-player[data-track='true']");
  if (player) {
    var lastTime = 0;
    var pendingPlayed = 0;
    var saving = false;
    var csrf = document.querySelector("input[name='csrf_token']");
    var status = document.querySelector("[data-watch-status]");

    function savePendingProgress(position) {
      if (!csrf || saving || pendingPlayed < 0.5) { return; }
      var played = Math.min(30, pendingPlayed);
      pendingPlayed -= played;
      saving = true;
      var body = new URLSearchParams();
      body.set("csrf_token", csrf.value);
      body.set("position_seconds", position.toFixed(2));
      body.set("played_seconds", played.toFixed(2));
      fetch(player.dataset.progressUrl, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" },
        body: body.toString(),
        credentials: "same-origin"
      }).then(function (response) {
        if (!response.ok) { throw new Error("Progress update failed."); }
        return response.json();
      }).then(function (result) {
        saving = false;
        if (status) {
          status.textContent = result.completed ? "Progress saved — lesson complete." : "Progress saved.";
        }
        savePendingProgress(lastTime);
      }).catch(function () {
        saving = false;
        pendingPlayed += played;
        if (status) { status.textContent = "Progress could not be saved. It will retry while you watch."; }
      });
    }

    function reportProgress(includePaused) {
      if (!csrf || document.hidden || (player.paused && !includePaused)) { return; }
      var currentTime = player.currentTime || 0;
      pendingPlayed += Math.max(0, Math.min(30, currentTime - lastTime));
      lastTime = currentTime;
      savePendingProgress(currentTime);
    }

    player.addEventListener("loadedmetadata", function () {
      var resume = Number(player.dataset.resumeSeconds || 0);
      if (resume > 5 && resume < player.duration - 5) { player.currentTime = resume; }
      lastTime = player.currentTime || 0;
    });
    player.addEventListener("play", function () { lastTime = player.currentTime || 0; });
    player.addEventListener("pause", function () { reportProgress(true); });
    player.addEventListener("ended", function () { reportProgress(true); });
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) { lastTime = player.currentTime || 0; }
    });
    window.setInterval(reportProgress, 15000);
  }

  var startExam = document.querySelector("form[data-exam-start]");
  if (startExam) {
    startExam.addEventListener("submit", function (event) {
      event.preventDefault();
      var message = document.querySelector("[data-exam-start-status]");
      if (!document.documentElement.requestFullscreen) {
        if (message) { message.textContent = "Fullscreen is not supported by this browser."; }
        return;
      }
      document.documentElement.requestFullscreen().then(function () {
        startExam.querySelector("[name='fullscreen_confirmed']").value = "1";
        startExam.submit();
      }).catch(function () {
        if (message) { message.textContent = "Allow fullscreen to begin the test."; }
      });
    });
  }

  var exam = document.querySelector("[data-exam-monitor]");
  if (exam) {
    var answerForm = exam.querySelector("form[data-exam-answers]");
    var csrfInput = answerForm && answerForm.querySelector("[name='csrf_token']");
    var status = exam.querySelector("[data-exam-status]");
    var fullscreenSeen = Boolean(document.fullscreenElement);
    var fullscreenConfirmed = answerForm &&
      answerForm.querySelector("[name='fullscreen_confirmed']");
    var examSubmitting = false;
    var violationReported = false;
    if (fullscreenSeen && fullscreenConfirmed) { fullscreenConfirmed.value = "1"; }

    function reportExamViolation(reason) {
      if (violationReported || examSubmitting || !csrfInput) { return; }
      violationReported = true;
      var body = new URLSearchParams();
      body.set("csrf_token", csrfInput.value);
      body.set("reason", reason);
      fetch(exam.dataset.violationUrl, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8" },
        body: body.toString(),
        credentials: "same-origin",
        keepalive: true
      }).then(function (response) {
        if (!response.ok) { throw new Error("Could not record the test interruption."); }
        if (status) { status.textContent = "This test attempt has been ended."; }
      }).catch(function () {
        violationReported = false;
        if (status) { status.textContent = "The test interruption could not be recorded. Please contact your teacher."; }
      });
    }

    var fullscreenButton = exam.querySelector("[data-enter-fullscreen]");
    if (fullscreenButton) {
      fullscreenButton.addEventListener("click", function () {
        if (!document.documentElement.requestFullscreen) {
          if (status) { status.textContent = "Fullscreen is not supported by this browser."; }
          return;
        }
        document.documentElement.requestFullscreen().then(function () {
          fullscreenSeen = true;
          if (fullscreenConfirmed) { fullscreenConfirmed.value = "1"; }
        }).catch(function () {
          if (status) { status.textContent = "Allow fullscreen to continue the test."; }
        });
      });
    }
    if (answerForm) {
      answerForm.addEventListener("submit", function (event) {
        if (!document.fullscreenElement || !fullscreenConfirmed || fullscreenConfirmed.value !== "1") {
          event.preventDefault();
          if (status) { status.textContent = "Enter fullscreen before submitting your answers."; }
          return;
        }
        examSubmitting = true;
      });
    }
    document.addEventListener("visibilitychange", function () {
      if (document.hidden) { reportExamViolation("tab_hidden"); }
    });
    document.addEventListener("fullscreenchange", function () {
      if (document.fullscreenElement) {
        fullscreenSeen = true;
        if (fullscreenConfirmed) { fullscreenConfirmed.value = "1"; }
      } else if (fullscreenSeen) {
        reportExamViolation("fullscreen_exit");
      }
    });
  }

  var loginButterfly = document.querySelector("[data-login-butterfly]");
  if (loginButterfly) {
    var maxX = Math.max(24, window.innerWidth - 90);
    var maxY = Math.max(48, window.innerHeight - 100);
    loginButterfly.style.setProperty("--butterfly-x", Math.round(Math.random() * maxX) + "px");
    loginButterfly.style.setProperty("--butterfly-y", Math.round(Math.random() * maxY) + "px");
    loginButterfly.style.setProperty("--butterfly-start-y", Math.round(Math.random() * maxY) + "px");
    loginButterfly.style.setProperty(
      "--butterfly-duration", (3.2 + Math.random() * 0.8).toFixed(2) + "s"
    );
  }
})();
