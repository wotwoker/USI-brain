// This immutable RUOD mirror is also used by download_images.py.
const ruodSource = 'https://huggingface.co/datasets/Mortallll/RUOD/resolve/c22094e45b7f78075339ed18663c778c3c7dc539/coco/';
const labels = { main: 'Main', visibility: 'Visibility', coral: 'Coral' };
const get = id => document.getElementById(id);
const subset = get('subset');
const picker = get('image-picker');
const frame = get('frame');
const status = get('status');
const original = get('original');

let manifest;
let selectedRows;
let generation = 0;

async function readManifest() {
  const response = await fetch('../data/image_manifest.csv');
  if (!response.ok) throw new Error('Could not load the index.');
  // The v1.0.0 manifest contains no quoted fields.
  const lines = (await response.text()).trim().split(/\r?\n/);
  const columns = lines.shift().split(',');
  return lines.map(line => {
    const cells = line.split(',');
    if (cells.length !== columns.length) throw new Error('Invalid index row.');
    return Object.fromEntries(columns.map((column, i) => [column, cells[i]]));
  });
}

function imageUrl(row) {
  if (row.source_id !== 'RUOD') return '../data/' + row.image;
  const path = row.source_relative_path;
  const split = path.startsWith('train/') ? 'train' : 'val';
  return ruodSource + split + '/' + encodeURIComponent(path.split('/').at(-1));
}

async function showImage() {
  const index = picker.selectedIndex;
  const row = selectedRows[index];
  const current = ++generation;
  frame.querySelector('img')?.remove();
  const url = imageUrl(row);
  original.href = url;
  original.hidden = false;
  get('previous').disabled = index === 0;
  get('next').disabled = index === selectedRows.length - 1;
  get('caption-id').textContent = row.image_id;
  get('position').textContent = (index + 1) + ' / ' + selectedRows.length;
  get('metadata').textContent = [labels[row.subset], row.source_id, row.width + ' × ' + row.height, row.qa_count + ' questions'].join(' · ');
  history.replaceState(null, '', '#' + row.image_id);
  status.textContent = 'Loading image…';
  try {
    const image = new Image();
    image.alt = row.source_id + ' underwater benchmark photograph, ' + row.image_id;
    image.referrerPolicy = 'no-referrer';
    image.src = url;
    await image.decode();
    if (current !== generation) return;
    frame.append(image);
    status.textContent = '';
  } catch {
    if (current === generation) status.textContent = 'This image could not be loaded from its source. See “Get the images” for the download command.';
  }
}

function applyFilter(preferredId) {
  selectedRows = manifest.filter(row => subset.value === 'all' || row.subset === subset.value);
  picker.replaceChildren(...selectedRows.map(row => new Option(row.image_id, row.image_id)));
  if (selectedRows.some(row => row.image_id === preferredId)) picker.value = preferredId;
  showImage();
}

function step(delta) {
  const index = picker.selectedIndex + delta;
  if (index < 0 || index >= selectedRows.length) return;
  picker.selectedIndex = index;
  showImage();
}

try {
  manifest = await readManifest();
  subset.disabled = picker.disabled = false;
  subset.addEventListener('change', () => applyFilter(picker.value));
  picker.addEventListener('change', showImage);
  get('previous').addEventListener('click', () => step(-1));
  get('next').addEventListener('click', () => step(1));
  window.addEventListener('hashchange', () => {
    const id = location.hash.slice(1);
    if (!selectedRows.some(row => row.image_id === id)) subset.value = 'all';
    applyFilter(id);
  });
  applyFilter(location.hash.slice(1) || manifest.find(row => row.source_id !== 'RUOD')?.image_id);
} catch {
  status.textContent = 'The image index could not be loaded. Refresh this page or open the image setup guide.';
}
