// The recap: how the map grew in the last week, month or year, as a short film. It can be saved as a video, which is recorded from
// the picture itself, so nothing of the page is on it: no memory's text, and the groups' names only if somebody asked for them.
import { $, element, setText } from "./dom.js";
import { recapAt, recapCard, recapPlan } from "./logic.mjs";

const FORMATS = [ // the first that this browser can record; Discord plays all of them
  ["video/mp4;codecs=avc1.640028", "mp4"], ["video/webm;codecs=vp9", "webm"], ["video/webm", "webm"],
];
const LONGEST_SIDE = 1920; // of the video
const FRAMES = 30; // a second
const BITS = 8_000_000; // a second
const KEEP_FILE_MS = 60_000; // until the browser has surely saved it
const TITLE_FONT = 'Bahnschrift, "Segoe UI Variable Display", "Segoe UI", system-ui, sans-serif'; // as --title in app.css

export const recordFormat = () => (typeof MediaRecorder === "undefined" ? undefined : FORMATS.find(([type]) => MediaRecorder.isTypeSupported(type)));

function paint(context, cloud, card, colors) { // one frame of the video: the ground, the map, the words
  const { width, height } = context.canvas;
  context.fillStyle = "#0C0C0D"; // --ground and the light of #cloud, as in app.css
  context.fillRect(0, 0, width, height);
  for (const [x, y, color] of [[0.92, -0.06, "127, 212, 255"], [0.24, 1.08, "152, 135, 239"]]) {
    const light = context.createRadialGradient(x * width, y * height, 0, x * width, y * height, 0.55 * width);
    light.addColorStop(0, `rgba(${color}, 0.13)`);
    light.addColorStop(1, `rgba(${color}, 0)`);
    context.fillStyle = light;
    context.fillRect(0, 0, width, height);
  }
  context.drawImage(cloud.canvas, 0, 0, width, height);

  const unit = height / 100;
  const write = (text, x, y, size, color, weight = 400, align = "left") => {
    context.font = `${weight} ${size * unit}px ${TITLE_FONT}`;
    context.fillStyle = color;
    context.textAlign = align;
    context.fillText(text, x, y);
  };
  const scale = width / cloud.width; // the names of the groups, where the page has them
  for (const { label, labelX, labelY, shade } of cloud.namesOnMap()) {
    context.globalAlpha = Math.max(0.25, shade);
    context.font = `600 ${17 * scale}px ${TITLE_FONT}`;
    context.fillStyle = "#FFFFFF";
    context.textAlign = "left";
    context.fillText(label, labelX * scale, (labelY + 16) * scale);
  }
  context.globalAlpha = 1;
  const left = 5 * unit;
  write(card.title, left, 9 * unit, 4.4, "#FFFFFF", 600);
  write(card.date, left, 13.5 * unit, 2.6, "#B7B7BC");
  write(card.number, left, 91 * unit, 13, "#FFFFFF", 300);
  const after = left + context.measureText(card.number).width + 2 * unit;
  write(card.words, after, 91 * unit, 3.6, "#B7B7BC");
  card.bars.forEach((bar, index) => {
    const y = (91 - 4.6 * (card.bars.length - 1 - index)) * unit;
    const right = width - left;
    context.fillStyle = colors.get(bar.group) || "#FFFFFF";
    context.fillRect(right - 34 * unit, y - 1.6 * unit, 28 * unit * bar.share, 1.2 * unit);
    write(String(bar.count), right, y, 2.6, "#F1F1F2", 600, "right");
    if (bar.name) write(bar.name, right - 36 * unit, y, 2.6, "#B7B7BC", 400, "right");
  });
}

export class Recap {
  // `page`: {cloud, nodes(), groups(), colors(), look(), begin(), end(), toast(text)}
  constructor(page) {
    this.page = page;
    this.playing = null; // {plan, start, options, shown, recording}
    this.frame = 0;
    // Nothing is drawn while the page is hidden: a video would go on with a picture that stands still.
    document.addEventListener("visibilitychange", () => {
      if (document.hidden && this.playing) this.stop(this.playing.recording ? "The video was not saved, because the page was hidden." : "");
    });
  }

  plan(period) { return recapPlan(this.page.nodes(), this.page.groups(), period); }

  play({ period, withNames, asVideo }) {
    this.stop();
    const { cloud } = this.page;
    const plan = this.plan(period);
    if (!plan.came.length) return;
    this.playing = { plan, start: null, options: { withNames, look: this.page.look() }, shown: 0, recording: null };
    this.page.begin();
    cloud.tour(withNames ? "groups" : "none");
    $("recap-card").hidden = false;
    this.show(recapAt(plan, 0));
    if (asVideo) this.record(period);
    this.frame = requestAnimationFrame((now) => this.next(now));
  }

  next(now) {
    const { playing, page } = this;
    playing.start ??= now;
    const at = recapAt(playing.plan, now - playing.start);
    this.show(at);
    const came = playing.plan.came.slice(playing.shown, at.count).map(({ id }) => id);
    playing.shown = at.count;
    if (came.length) page.cloud.recall(came); // each lights up as it comes
    if (at.phase === "done") this.finish();
    else this.frame = requestAnimationFrame((then) => this.next(then));
  }

  show(at) {
    const card = this.playing.card = recapCard(this.playing.plan, at, this.playing.options);
    this.page.cloud.setCutoff(at.cutoff);
    for (const part of ["title", "date", "number", "words"]) setText(`recap-${part}`, card[part]);
    if ($("recap-bars").childElementCount === card.bars.length) return;
    $("recap-bars").replaceChildren(...card.bars.map((bar) => {
      const row = element("li");
      const line = element("span", undefined, "line");
      line.style.setProperty("--share", bar.share);
      line.style.setProperty("--dot", this.page.colors().get(bar.group) || "");
      row.append(element("span", bar.name), line, element("span", String(bar.count)));
      return row;
    }));
  }

  record(period) {
    const { cloud } = this.page;
    const [type, ending] = recordFormat();
    const shrink = Math.min(1, LONGEST_SIDE / Math.max(cloud.canvas.width, cloud.canvas.height));
    const canvas = element("canvas");
    canvas.width = 2 * Math.round((cloud.canvas.width * shrink) / 2); // a video's sides are even
    canvas.height = 2 * Math.round((cloud.canvas.height * shrink) / 2);
    const context = canvas.getContext("2d");
    const { playing } = this;
    cloud.afterFrame = () => paint(context, cloud, playing.card, this.page.colors()); // right after the map: its canvas is empty later
    const recorder = new MediaRecorder(canvas.captureStream(FRAMES), { mimeType: type, videoBitsPerSecond: BITS });
    const parts = [];
    recorder.addEventListener("dataavailable", (event) => parts.push(event.data));
    recorder.addEventListener("stop", () => {
      if (!playing.isWhole) return;
      const link = element("a");
      link.href = URL.createObjectURL(new Blob(parts, { type: type.split(";")[0] }));
      link.download = `neuro-${period}.${ending}`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), KEEP_FILE_MS);
      this.page.toast(`Saved to your downloads as ${link.download}.`);
    });
    recorder.start();
    playing.recording = recorder;
  }

  finish() {
    this.playing.isWhole = true;
    this.stop();
  }

  stop(why = "") {
    const { playing } = this;
    if (!playing) return;
    cancelAnimationFrame(this.frame);
    this.playing = null;
    playing.recording?.stop();
    this.page.cloud.afterFrame = null;
    this.page.cloud.tour(null);
    $("recap-card").hidden = true;
    $("recap-bars").replaceChildren();
    this.page.end();
    if (why) this.page.toast(why);
  }
}

