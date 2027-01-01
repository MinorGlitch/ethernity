import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { kitDir } from "./support.mjs";

export async function checkScannerImages(page) {
  const frames = [];
  for (const name of ["v1-main", "v1-text", "v2-shard"]) {
    const png = await readFile(resolve(kitDir, "tests", "fixtures", `scanner-${name}.png`));
    frames.push({ name, image: `data:image/png;base64,${png.toString("base64")}` });
  }
  await page.evaluate(async (frames) => {
    const check = (condition, message) => {
      if (!condition) throw new Error(message);
    };
    const originalMedia = Object.getOwnPropertyDescriptor(navigator, "mediaDevices");
    const originalPlay = HTMLMediaElement.prototype.play;
    const originalDraw = CanvasRenderingContext2D.prototype.drawImage;
    let image;
    let stops = 0;
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        async getUserMedia({ audio, video } = {}) {
          // The build renames properties, and a browser refuses option names it does not know.
          check(
            audio === false && video?.facingMode?.ideal === "environment",
            "The kit did not ask for the rear camera",
          );
          const stream = new MediaStream();
          stream.getTracks = () => [
            {
              stop() {
                stops += 1;
              },
            },
          ];
          return stream;
        },
      },
    });
    HTMLMediaElement.prototype.play = async function () {
      Object.defineProperty(this, "videoWidth", { configurable: true, value: image.width });
      Object.defineProperty(this, "videoHeight", { configurable: true, value: image.height });
    };
    CanvasRenderingContext2D.prototype.drawImage = function (source, ...args) {
      return originalDraw.call(this, source instanceof HTMLVideoElement ? image : source, ...args);
    };
    try {
      for (const frame of frames) {
        document.getElementById("reset").click();
        image = new Image();
        image.src = frame.image;
        await image.decode();
        // An inverted code at the edge cannot be read from just the center crop.
        if (frame.name === "v1-text") {
          const wide = document.createElement("canvas");
          wide.width = image.width * 3;
          wide.height = image.height;
          const ctx = wide.getContext("2d");
          ctx.drawImage(image, 0, 0);
          ctx.globalCompositeOperation = "difference";
          ctx.fillStyle = "white";
          ctx.fillRect(0, 0, image.width, image.height);
          image = wide;
        }
        const panel = document.getElementById("scanner");
        const video = panel.querySelector("video");
        panel.querySelector("button").click();
        for (
          let attempt = 0;
          attempt < 100 && !panel.textContent.includes("Scan complete");
          attempt++
        ) {
          await new Promise((resolve) => setTimeout(resolve, 20));
        }
        check(
          panel.textContent.includes("Scan complete"),
          `Could not scan ${frame.name}: ${panel.textContent}`,
        );
        check(!video.srcObject && video.hidden, "Completed scan kept the camera running");
        await new Promise((resolve) => setTimeout(resolve, 0));
        const status = document.getElementById("page-status").textContent;
        check(status.includes("Added 1 part."), `Scanned ${frame.name} was rejected: ${status}`);
        check(
          document
            .getElementById("progress")
            .textContent.includes(frame.name === "v2-shard" ? "1 of 2 needed" : "Backup"),
          `Scanned ${frame.name} was not collected`,
        );
      }
      check(stops === frames.length, "Scanner leaked or stopped a camera more than once");
      document.getElementById("reset").click();
    } finally {
      HTMLMediaElement.prototype.play = originalPlay;
      CanvasRenderingContext2D.prototype.drawImage = originalDraw;
      if (originalMedia) Object.defineProperty(navigator, "mediaDevices", originalMedia);
      else delete navigator.mediaDevices;
    }
  }, frames);
}
