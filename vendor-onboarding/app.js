const documents = [
  { id: "incorporation", title: "Certificate of Incorporation", required: true },
  { id: "pan", title: "Company PAN Card", required: true },
  { id: "gst", title: "GST Registration Certificate(s)", description: "Select one or more certificates", multiple: true, required: true },
  { id: "udyam", title: "Udyam / MSME Certificate", required: false },
  { id: "msmed", title: "MSMED Declaration Letter", required: false },
  { id: "cbre-form", title: "CBRE Vendor Setup / Vendor Onboarding Form", description: "Duly completed, signed and stamped", required: true },
  { id: "agreement", title: "Signed Agreement", required: true },
  { id: "cheque", title: "Cancelled Cheque", required: true },
  { id: "bank-letter", title: "Bank Certificate / Beneficiary Bank Letter", required: true },
];

const acceptedExtensions = /\.(pdf|jpe?g|png)$/i;
const fileState = new Map();
const documentList = document.getElementById("document-list");
const requiredCount = documents.filter((document) => document.required).length;

function documentIcon() {
  return '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5.5 2.75h6l4 4v10.5H5.5A1.5 1.5 0 0 1 4 15.75v-11a2 2 0 0 1 1.5-2Z"/><path d="M11.5 3v4h4M7 11h6M7 14h4"/></svg>';
}

function uploadIcon() {
  return '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 13V4m-3.5 3.5L10 4l3.5 3.5M4 12.5v3A1.5 1.5 0 0 0 5.5 17h9a1.5 1.5 0 0 0 1.5-1.5v-3"/></svg>';
}

function renderDocuments() {
  documentList.innerHTML = documents.map((document) => {
    const files = fileState.get(document.id);
    const error = fileState.get(`${document.id}-error`);
    const fileActions = files
      ? `${files.map((file, index) => `<span class="file-name" title="${escapeAttribute(file.name)}">${escapeHtml(file.name)}</span><span class="file-status">Added</span><button class="remove-file" type="button" data-remove="${document.id}" data-index="${index}" aria-label="Remove ${escapeAttribute(file.name)}">Remove</button>`).join("")}${document.multiple ? `<label class="upload-trigger" for="file-${document.id}">${uploadIcon()}Add another<input class="visually-hidden" id="file-${document.id}" type="file" accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png" data-file="${document.id}" multiple aria-label="Add another ${escapeAttribute(document.title)}"></label>` : ""}`
      : `<label class="upload-trigger" for="file-${document.id}">${uploadIcon()}Choose file<input class="visually-hidden" id="file-${document.id}" type="file" accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png" data-file="${document.id}"${document.multiple ? " multiple" : ""} aria-label="Choose ${escapeAttribute(document.title)}"></label>`;

    return `
      <article class="document-card${files ? " has-file" : ""}" data-document-id="${document.id}">
        <span class="document-icon">${documentIcon()}</span>
        <div class="document-content">
          <div class="document-title-line">
            <h3 class="document-title">${document.title}</h3>
            <span class="document-badge${document.required ? " required" : ""}">${document.required ? "REQUIRED" : "OPTIONAL"}</span>
          </div>
          ${document.description ? `<p class="document-description">${document.description}</p>` : ""}
          <div class="document-actions">
            ${fileActions}
          </div>
          ${error ? `<p class="document-error" role="alert">${escapeHtml(error)}</p>` : ""}
        </div>
      </article>`;
  }).join("");
  updateProgress();
}

function escapeHtml(value) {
  return value.replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function escapeAttribute(value) {
  return escapeHtml(value);
}

function updateProgress() {
  const uploaded = documents.filter((document) => document.required && fileState.has(document.id)).length;
  const percent = Math.round((uploaded / requiredCount) * 100);
  document.getElementById("upload-count").textContent = `${uploaded} of ${requiredCount}`;
  document.getElementById("progress-value").textContent = `${percent}%`;
  document.getElementById("progress-ring").style.background = `conic-gradient(var(--green) ${percent * 3.6}deg, #eaf0eb 0deg)`;
  document.getElementById("progress-ring").setAttribute("aria-label", `${percent} percent complete`);
  document.getElementById("overall-progress-bar").style.width = `${percent}%`;
  document.getElementById("continue-button").disabled = uploaded !== requiredCount;
  document.getElementById("completion-message").hidden = uploaded !== requiredCount;
}

function addFiles(id, selectedFiles) {
  const document = documents.find((item) => item.id === id);
  const files = Array.from(selectedFiles);
  fileState.delete(`${id}-error`);
  if (files.some((file) => !acceptedExtensions.test(file.name))) {
    fileState.set(`${id}-error`, "Choose a PDF, JPG or PNG file.");
    renderDocuments();
    return;
  }

  const currentFiles = document.multiple ? fileState.get(id) || [] : [];
  fileState.set(id, [...currentFiles, ...files]);
  renderDocuments();
}

documentList.addEventListener("change", (event) => {
  const input = event.target.closest("input[data-file]");
  if (!input || !input.files || input.files.length === 0) return;
  addFiles(input.dataset.file, input.files);
});

documentList.addEventListener("click", (event) => {
  const removeButton = event.target.closest("button[data-remove]");
  if (!removeButton) return;
  const id = removeButton.dataset.remove;
  const files = fileState.get(id) || [];
  files.splice(Number(removeButton.dataset.index), 1);
  if (files.length) fileState.set(id, files);
  else fileState.delete(id);
  fileState.delete(`${id}-error`);
  renderDocuments();
});

documentList.addEventListener("dragover", (event) => {
  const card = event.target.closest(".document-card");
  if (!card) return;
  event.preventDefault();
  card.classList.add("is-dragging");
});

documentList.addEventListener("dragleave", (event) => {
  const card = event.target.closest(".document-card");
  if (card && !card.contains(event.relatedTarget)) card.classList.remove("is-dragging");
});

documentList.addEventListener("drop", (event) => {
  const card = event.target.closest(".document-card");
  if (!card) return;
  event.preventDefault();
  card.classList.remove("is-dragging");
  if (!event.dataTransfer.files.length) return;
  addFiles(card.dataset.documentId, event.dataTransfer.files);
});

function showPage(pageToShow) {
  const welcome = pageToShow === "welcome";
  document.getElementById("welcome-page").hidden = !welcome;
  document.getElementById("welcome-page").classList.toggle("active", welcome);
  document.getElementById("documents-page").hidden = welcome;
  document.getElementById("documents-page").classList.toggle("active", !welcome);
  window.scrollTo({ top: 0, behavior: "smooth" });
}

document.getElementById("start-button").addEventListener("click", () => showPage("documents"));
document.getElementById("back-button").addEventListener("click", () => showPage("welcome"));
document.getElementById("home-link").addEventListener("click", (event) => {
  event.preventDefault();
  showPage("welcome");
});
document.getElementById("continue-button").addEventListener("click", () => {
  document.getElementById("completion-message").scrollIntoView({ behavior: "smooth", block: "center" });
});

renderDocuments();
