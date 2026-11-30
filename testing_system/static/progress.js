const progress = document.querySelector("[data-progress-url]");

if (progress) {
  const check = async () => {
    try {
      const response = await fetch(progress.dataset.progressUrl, { cache: "no-store" });
      if (response.ok) {
        const current = await response.json();
        if (current.status !== progress.dataset.status || String(current.completed) !== progress.dataset.completed) {
          window.location.reload();
          return;
        }
      }
    } catch {
      // The next poll retries after a temporary connection failure.
    }
    window.setTimeout(check, 1000);
  };
  window.setTimeout(check, 1000);
}
