const fileInput = document.querySelector("#menu-files");
const filePreviews = document.querySelector("#file-previews");
const previewUrls = new Set();

if (fileInput && filePreviews) {
  fileInput.addEventListener("change", () => {
    previewUrls.forEach((url) => URL.revokeObjectURL(url));
    previewUrls.clear();
    filePreviews.replaceChildren();
    for (const file of fileInput.files) {
      const item = document.createElement("figure");
      item.className = "upload-preview";
      if (file.type.startsWith("image/")) {
        const image = document.createElement("img");
        image.src = URL.createObjectURL(file);
        image.alt = "";
        previewUrls.add(image.src);
        image.addEventListener("load", () => {
          URL.revokeObjectURL(image.src);
          previewUrls.delete(image.src);
        }, { once: true });
        image.addEventListener("error", () => {
          URL.revokeObjectURL(image.src);
          previewUrls.delete(image.src);
        }, { once: true });
        item.append(image);
      } else {
        const fileType = document.createElement("span");
        fileType.className = "upload-file-type";
        fileType.textContent = "HTML";
        item.append(fileType);
      }
      const caption = document.createElement("figcaption");
      caption.textContent = file.name;
      item.append(caption);
      filePreviews.append(item);
    }
  });
}

document.querySelectorAll("[data-remove-import-item]").forEach((button) => {
  button.addEventListener("click", () => button.closest("tr").remove());
});
