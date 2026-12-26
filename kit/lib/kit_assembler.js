/* Copyright (C) 2026 Alex Stoyanov. SPDX-License-Identifier: GPL-3.0-or-later */

// This function is bundled on its own into the printed startup QR. Keep its dependencies
// inside the function so that the recovery app and scanner never enter the startup page.
export function mountKitAssembler(config) {
  const [kitId, total, encodedSize, compression, partSize] = config;
  // Every group of up to 32 parts has two spares. The parts take turns between the groups.
  const groups = Math.ceil((total - 2) / 34);
  const partCount = total - 2 - 2 * groups;
  const scanned = [];
  const byId = (id) => document.getElementById(id);
  const input = byId("scans");
  const status = byId("status");
  const notice = byId("notice");
  const save = byId("save");
  const alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ$%*+-./:";
  const header = /^EK1:([0-9A-F]{12}):([0-9A-F]{4}):([0-9A-F]{4}):([0-9A-F]{4}):([0-9A-F]{8}):/;

  function checksum(text) {
    let crc = -1;
    for (const char of text) {
      crc ^= char.charCodeAt(0);
      for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (-(crc & 1) & 0xedb88320);
    }
    return (crc ^ -1) >>> 0;
  }

  const isLost = (index) => !scanned[index];
  const sparesOf = (group) => [total - 2 * (groups - group) + 1, total - 2 * (groups - group) + 2];

  // The QR numbers of the parts in a group, in the order they are added up in.
  function partsOf(group) {
    const numbers = [];
    for (let part = group; part < partCount; part += groups) numbers.push(part + 3);
    return numbers;
  }

  function sizeOf(index) {
    const part = index - 3;
    if (part < partCount) return Math.min(partSize, encodedSize - part * partSize);
    const spare = part - partCount;
    return spare % 2 ? partSize + partsOf((spare - 1) / 2).length - 1 : partSize;
  }

  function refresh() {
    let needed = 0;
    const useful = [];
    const replaced = [];
    for (let group = 0; group < groups; group++) {
      const lost = partsOf(group).filter(isLost);
      const lostSpares = sparesOf(group).filter(isLost);
      const short = lost.length + lostSpares.length - 2;
      if (short > 0) {
        needed += short;
        useful.push(...lost, ...lostSpares);
      } else replaced.push(...lost);
    }
    status.textContent = needed
      ? `${partCount - needed} of ${partCount} codes added. Add ${groups > 1 ? "" : "any "}${needed} of these: ${useful.sort((a, b) => a - b).join(", ")}`
      : `Ready to save.${replaced.length ? ` The spares replace QR ${replaced.join(" and ")}.` : ""}`;
    save.disabled = needed > 0;
  }

  // Work out the lost parts of a group. The first spare is the sum of its parts, digit by digit.
  // The second is the same sum with the parts shifted by 0, 1, 2 and so on, so that at every
  // digit it holds only one that is not known yet.
  function rebuild(group) {
    const numbers = partsOf(group);
    const digits = (index) => Array.from(scanned[index] || "", (char) => alphabet.indexOf(char));
    const rows = numbers.map(digits);
    const sums = sparesOf(group).map(digits);
    const lost = [...rows.keys()].filter((row) => isLost(numbers[row]));
    for (let place = 0; place < partSize; place++)
      lost.forEach((row, turn) => {
        const shift = lost.length > 1 ? 1 - turn : sums[0].length ? 0 : 1;
        let digit = sums[shift][place + row * shift];
        rows.forEach((other, i) => {
          if (i !== row) digit -= other[place + (row - i) * shift] || 0;
        });
        rows[row][place] = ((digit % 44) + 44) % 44;
      });
    return rows.map((row, i) =>
      row
        .slice(0, sizeOf(numbers[i]))
        .map((digit) => alphabet[digit])
        .join(""),
    );
  }

  function add(text) {
    notice.textContent = "";
    try {
      // A scan of every page also holds the text of the two startup codes.
      let remaining = text.replace(/\s/g, "").replace(/<!doctypehtml>.*?(?=EK1:|$)/g, "");
      if (!remaining) throw Error("Paste a scan first.");
      while (remaining) {
        const match = remaining.match(header);
        if (!match) throw Error("Invalid scan. Copy all text.");
        const [, id, indexHex, totalHex, lengthHex, crcHex] = match;
        const index = Number.parseInt(indexHex, 16);
        const length = Number.parseInt(lengthHex, 16);
        if (id !== kitId || Number.parseInt(totalHex, 16) !== total)
          throw Error("This fragment belongs to another kit.");
        const data = remaining.slice(match[0].length, match[0].length + length);
        if (
          index < 3 ||
          index > total ||
          length !== sizeOf(index) ||
          data.length !== length ||
          [...data].some((char) => !alphabet.includes(char)) ||
          checksum(match[0].slice(0, -9) + data) !== Number.parseInt(crcHex, 16)
        )
          throw Error(`Damaged QR ${index}. Scan it again.`);
        if (scanned[index] && scanned[index] !== data)
          throw Error(`Conflicting QR ${index}. Existing part kept.`);
        scanned[index] = data;
        remaining = remaining.slice(match[0].length + length);
      }
      input.value = "";
    } catch (error) {
      notice.textContent = error.message;
    }
    refresh();
  }

  byId("add").onclick = () => add(input.value);
  byId("file").onchange = async (event) => {
    try {
      const texts = [];
      for (const file of event.target.files) texts.push(await file.text());
      add(texts.join("\n"));
    } catch {
      notice.textContent = "Could not read this text file.";
    }
    event.target.value = "";
  };
  save.onclick = async () => {
    if (save.disabled) return;
    save.disabled = true;
    notice.textContent = "Checking kit...";
    try {
      const rebuilt = Array.from({ length: groups }, (_, group) => rebuild(group));
      const text = Array.from(
        { length: partCount },
        (_, part) => rebuilt[part % groups][Math.floor(part / groups)],
      ).join("");
      // Each 15-byte block uses 22 digits. The final block has one exact digit
      // count for its byte length; BigInt preserves all 120 bits, including zeros.
      const digitCounts = [0, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18, 20, 21, 22];
      const tailBytes = digitCounts.indexOf(text.length % 22);
      if (tailBytes < 0) throw Error("Invalid kit data.");
      const bytes = new Uint8Array(Math.floor(text.length / 22) * 15 + tailBytes);
      let offset = 0;
      for (let i = 0; i < text.length; i += 22) {
        const length = Math.min(22, text.length - i);
        const count = digitCounts.indexOf(length);
        let value = 0n;
        for (let j = length - 1; j >= 0; j--)
          value = value * 44n + BigInt(alphabet.indexOf(text[i + j]));
        for (let j = count - 1; j >= 0; j--) {
          bytes[offset + j] = Number(value & 255n);
          value >>= 8n;
        }
        if (value !== 0n) throw Error("Invalid kit data.");
        offset += count;
      }
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream(compression));
      const reader = stream.getReader();
      const chunks = [];
      let size = 0;
      try {
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          size += value.length;
          if (size > 1000000) throw Error("Kit is too large.");
          chunks.push(value);
        }
      } catch (error) {
        await reader.cancel().catch(() => {});
        throw error;
      } finally {
        reader.releaseLock();
      }
      const html = await new Blob(chunks).text();
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([html], { type: "text/html" }));
      link.download = "recovery_kit.bundle.html";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      notice.textContent = "Saved. Open the downloaded HTML.";
    } catch {
      notice.textContent = "Could not rebuild the kit. Check your scans and browser support.";
    }
    refresh();
  };
  refresh();
}
