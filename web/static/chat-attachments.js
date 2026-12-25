// ── Drag & drop + button + paste attach text/image files ─────────────────
const DROP_MAX_BYTES = 256 * 1024;
const IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
const IMAGE_MAX_BYTES = 4 * 1024 * 1024;
const IMAGE_MAX_COUNT = 4;
let pendingImages = [];
const imagePreviewBar = document.getElementById('image-preview-bar');

const dropIndicator = document.createElement('div');
dropIndicator.className = 'drop-indicator';
dropIndicator.innerHTML = '<div>' + escapeHtml(T.dropHint) + '</div>';
document.body.appendChild(dropIndicator);

function renderImagePreviews() {
    if (!imagePreviewBar) return;
    imagePreviewBar.innerHTML = '';
    if (!pendingImages.length) {
        imagePreviewBar.hidden = true;
        return;
    }
    pendingImages.forEach(function (img, idx) {
        const chip = document.createElement('div');
        chip.className = 'image-preview-chip';
        const thumb = document.createElement('img');
        thumb.src = 'data:' + img.mime_type + ';base64,' + img.data;
        thumb.alt = img.name || 'image';
        const nameEl = document.createElement('span');
        nameEl.className = 'image-preview-name';
        nameEl.textContent = img.name || 'image';
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.className = 'image-preview-remove';
        rm.textContent = '×';
        rm.title = T.imageRemove || 'Remove image';
        rm.setAttribute('aria-label', T.imageRemove || 'Remove image');
        rm.addEventListener('click', function () {
            pendingImages.splice(idx, 1);
            renderImagePreviews();
        });
        chip.appendChild(thumb);
        chip.appendChild(nameEl);
        chip.appendChild(rm);
        imagePreviewBar.appendChild(chip);
    });
    imagePreviewBar.hidden = false;
}

function clearPendingImages() {
    pendingImages = [];
    renderImagePreviews();
}

function addImageAttachment(file) {
    if (!file) return;
    const mime = (file.type || '').toLowerCase();
    if (!IMAGE_MIMES.has(mime)) {
        toast(T.imageUnsupported || 'Unsupported image type', 'error');
        return;
    }
    if (pendingImages.length >= IMAGE_MAX_COUNT) {
        toast(fillT(T.imageLimit || 'Max __D__ images per turn', IMAGE_MAX_COUNT), 'error');
        return;
    }
    if (file.size > IMAGE_MAX_BYTES) {
        toast(fillT(T.imageTooLarge || 'Image too large (max __D__ MB)', IMAGE_MAX_BYTES / (1024 * 1024)), 'error');
        return;
    }
    const reader = new FileReader();
    reader.onload = function () {
        const result = String(reader.result || '');
        const commaIdx = result.indexOf(',');
        const b64 = commaIdx >= 0 ? result.slice(commaIdx + 1) : result;
        if (!b64) { toast(T.fileReadFailed, 'error'); return; }
        if (pendingImages.length >= IMAGE_MAX_COUNT) {
            toast(fillT(T.imageLimit || 'Max __D__ images per turn', IMAGE_MAX_COUNT), 'error');
            return;
        }
        const name = file.name || ('pasted-' + (pendingImages.length + 1) + '.' + (mime.split('/')[1] || 'png'));
        pendingImages.push({ mime_type: mime, data: b64, name: name });
        renderImagePreviews();
        textarea.focus();
        toast(fillT(T.imageAttached || 'Image "__D__" attached', name), 'success');
    };
    reader.onerror = function () { toast(T.fileReadFailed, 'error'); };
    reader.readAsDataURL(file);
}

function insertTextFile(file) {
    if (!file) return;
    if (file.size > DROP_MAX_BYTES) {
        toast(fillT(T.fileTooLarge, DROP_MAX_BYTES / 1024), 'error');
        return;
    }
    const reader = new FileReader();
    reader.onload = function () {
        const content = String(reader.result || '');
        const sep = textarea.value.trim() ? '\n\n' : '';
        textarea.value += sep + T.fileContentLabel + ' `' + file.name + '`:\n\n```\n' + content + '\n```\n';
        autoGrow();
        textarea.focus();
        toast(fillT(T.fileInserted, file.name), 'success');
    };
    reader.onerror = function () { toast(T.fileReadFailed, 'error'); };
    reader.readAsText(file);
}

function handleSelectedFiles(fileList) {
    if (!fileList || !fileList.length) return;
    Array.from(fileList).forEach(function (file) {
        if (file && file.type && IMAGE_MIMES.has(file.type.toLowerCase())) {
            addImageAttachment(file);
        } else {
            insertTextFile(file);
        }
    });
}

const attachBtn = document.getElementById('attach-file-btn');
const attachInput = document.getElementById('attach-file-input');
if (attachBtn && attachInput) {
    attachBtn.addEventListener('click', function () { attachInput.click(); });
    attachInput.addEventListener('change', function () {
        handleSelectedFiles(attachInput.files);
        attachInput.value = '';
    });
}

textarea.addEventListener('paste', function (e) {
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    let handledImage = false;
    Array.from(items).forEach(function (item) {
        if (item.kind === 'file' && item.type && IMAGE_MIMES.has(item.type.toLowerCase())) {
            const f = item.getAsFile();
            if (f) {
                addImageAttachment(f);
                handledImage = true;
            }
        }
    });
    if (handledImage) e.preventDefault();
});

function dragHasFiles(e) {
    const t = e.dataTransfer;
    return t && t.types && Array.prototype.indexOf.call(t.types, 'Files') !== -1;
}
let dragCounter = 0;
document.addEventListener('dragenter', function (e) {
    if (!dragHasFiles(e)) return;
    e.preventDefault(); dragCounter++; dropIndicator.classList.add('show');
});
document.addEventListener('dragleave', function (e) {
    if (!dragHasFiles(e)) return;
    e.preventDefault(); dragCounter--;
    if (dragCounter <= 0) { dragCounter = 0; dropIndicator.classList.remove('show'); }
});
document.addEventListener('dragover', function (e) { if (dragHasFiles(e)) e.preventDefault(); });
document.addEventListener('drop', function (e) {
    if (!dragHasFiles(e)) return;
    e.preventDefault();
    dragCounter = 0;
    dropIndicator.classList.remove('show');
    handleSelectedFiles(e.dataTransfer.files);
});
