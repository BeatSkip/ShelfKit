"use strict";

/* Reference pictures in an AI chat box (Templates and Develop). Loaded after app.js.
 *
 *   const refs = aiRefs(form, textarea, foot);   paste, drop or pick pictures
 *   refs.images()   data URLs for the request's `images`
 *   refs.clear()
 *
 * Links need nothing here: the server opens the ones that are typed (ai/refs.py).
 */
(function () {
  const MAX = 5;
  const SIDE = 1568;            // what the server keeps too (ai/refs.py)

  /** A picture file as a data URL, made smaller first: a phone photo is many megabytes. */
  async function shrink(file) {
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, SIDE / Math.max(bitmap.width, bitmap.height));
    const canvas = el("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const pen = canvas.getContext("2d");
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, canvas.width, canvas.height);
    pen.imageSmoothingQuality = "high";
    pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    const photo = file.type === "image/jpeg" || file.type === "image/webp";
    return canvas.toDataURL(photo ? "image/jpeg" : "image/png", 0.9);
  }

  window.aiRefs = function aiRefs(form, textarea, foot) {
    let pictures = [];
    const strip = el("div", "ai-refs");
    textarea.after(strip);

    function draw() {
      strip.replaceChildren(...pictures.map((src, i) => {
        const item = el("span", "ai-ref");
        const img = el("img");
        img.src = src;
        img.alt = `Reference picture ${i + 1}`;
        const drop = el("button", null, "×");
        drop.type = "button";
        drop.setAttribute("aria-label", `Remove reference picture ${i + 1}`);
        drop.addEventListener("click", () => {
          pictures = pictures.filter((_, at) => at !== i);
          draw();
          textarea.focus();
        });
        item.append(img, drop);
        return item;
      }));
    }

    async function add(files) {
      for (const file of files) {
        if (pictures.length >= MAX) {
          toast(`At most ${MAX} pictures at a time`, "bad");
          return;
        }
        try {
          const src = await shrink(file);
          if (pictures.length < MAX) pictures = [...pictures, src];
          draw();
        } catch {
          toast(`${file.name || "That file"} is not a picture this browser can read`, "bad");
        }
      }
    }

    const picturesIn = (data) => [...(data?.files || [])].filter((f) => f.type.startsWith("image/"));
    textarea.addEventListener("paste", (event) => {
      const files = picturesIn(event.clipboardData);
      // Word and Excel put a picture of the text next to the text: then the text is meant
      if (!files.length || event.clipboardData.getData("text/plain").trim()) return;
      event.preventDefault();
      add(files);
    });
    form.addEventListener("dragover", (event) => {
      if (![...event.dataTransfer.types].includes("Files")) return;
      event.preventDefault();
      form.classList.add("dropping");
    });
    form.addEventListener("dragleave", (event) => {
      if (!form.contains(event.relatedTarget)) form.classList.remove("dropping");
    });
    form.addEventListener("drop", (event) => {
      form.classList.remove("dropping");
      if (!event.dataTransfer.files.length) return;
      event.preventDefault();
      const files = picturesIn(event.dataTransfer);
      if (files.length) add(files);
      else toast("Only pictures can be added here", "bad");
    });

    const input = el("input");
    input.type = "file";
    input.accept = "image/*";
    input.multiple = true;
    input.hidden = true;
    input.addEventListener("change", () => { add([...input.files]); input.value = ""; });
    const pick = el("button", "quiet ai-pick");
    pick.type = "button";
    pick.innerHTML = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 11.5l-8.2 8.2a5 5 0 0 1-7.1-7.1l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7l-8.5 8.5a1.7 1.7 0 0 1-2.4-2.4l7.8-7.8"/></svg>';
    pick.setAttribute("aria-label", "Add picture");
    pick.title = "Add picture. Or paste or drop one here. Links in your message are opened and read";
    pick.addEventListener("click", () => input.click());
    foot.prepend(pick, input);

    return {
      images: () => [...pictures],
      clear: () => { pictures = []; draw(); },
    };
  };
}());
