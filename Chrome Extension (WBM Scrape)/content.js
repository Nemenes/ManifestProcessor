document.addEventListener("PROCESS_LISTINGS_EVENT", (e) => {
  chrome.runtime.sendMessage(e.detail, (res) => {
    console.log("RESULT:", res);
  });
});