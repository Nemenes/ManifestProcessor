const FORMAT_CHUNK = (text, index, total, snapshot, page) => {
  return `CHUNK ${index} / ${total} | snapshot=${snapshot} | page=${page}\n\`\`\`\n${text}\n\`\`\``;
};

const FORMAT_SUMMARY = (count) => {
  return `Sent ${count} new listings`;
};

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {

  if (msg.type === "CLEAR_STORAGE") {
    chrome.storage.local.clear(() => {
      sendResponse({ cleared: true });
    });
    return true;
  }

  if (msg.type !== "PROCESS_LISTINGS") return;

  (async () => {
    const WEBHOOK_URL = msg.url;
    const incoming = msg.lines;

    const data = await chrome.storage.local.get(["all_ids", "unique_ids"]);

    const all_ids = data.all_ids || [];
    const unique_ids = new Set(data.unique_ids || []);

    const newItems = [];

    for (const line of incoming) {
      const id = line.split(" | ")[0];

      all_ids.push(line);

      if (!unique_ids.has(id)) {
        unique_ids.add(id);
        newItems.push(line);
      }
    }

    await chrome.storage.local.set({
      all_ids,
      unique_ids: Array.from(unique_ids)
    });

    if (newItems.length > 0) {
      const groups = {};

      for (const line of newItems) {
        const parts = line.split(" | ");
        const meta = parts[2] || "";

        const snapshotMatch = meta.match(/snapshot=(\d+)/);
        const pageMatch = meta.match(/page=(\d+\/\d+)/);

        const snapshot = snapshotMatch ? snapshotMatch[1] : "unknown";
        const page = pageMatch ? pageMatch[1] : "unknown";

        const key = `${snapshot}|${page}`;

        if (!groups[key]) {
          groups[key] = { snapshot, page, lines: [] };
        }

        groups[key].lines.push(line);
      }

      const sortedGroups = Object.values(groups).sort((a, b) => {
        const pa = parseInt(a.page.split("/")[0]) || 0;
        const pb = parseInt(b.page.split("/")[0]) || 0;
        return pa - pb;
      });

      for (const group of sortedGroups) {
        const { snapshot, page, lines } = group;

        const chunks = [];
        let current = "";

        for (const line of lines) {
          if ((current + line + "\n").length > 1800) {
            chunks.push(current);
            current = "";
          }
          current += line + "\n";
        }
        if (current) chunks.push(current);

        const totalChunks = chunks.length;

        for (let i = 0; i < chunks.length; i++) {
          const chunk = chunks[i];

          await fetch(WEBHOOK_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              content: FORMAT_CHUNK(chunk.trim(), i + 1, totalChunks, snapshot, page)
            })
          });

          await new Promise(r => setTimeout(r, 1200));
        }
      }

      await fetch(WEBHOOK_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content: FORMAT_SUMMARY(newItems.length)
        })
      });
    }

    sendResponse({
      newSent: newItems.length,
      totalSeen: all_ids.length,
      uniqueTotal: unique_ids.size
    });
  })();

  return true;
});