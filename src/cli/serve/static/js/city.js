// The geometry of the code map: folders are districts, files are blocks. It lays the ground out as
// cli/code_city.py does for the picture. Nothing here touches the page.

export const MAX_BLOCKS = 3000;
export const COLORS = ["#0e3d7e", "#1757ac", "#2370cd", "#338ced", "#6aabf1", "#9dc8f7", "#cce3fd"];
const STEPS = [3, 6, 10, 16, 26, 50]; // complexity from which the next color starts
const HALF = 50; // the ground reaches from -50 to 50, whatever the size of the project
const TALLEST = 30;
const MAX_DEPTH = 8; // folders below that are drawn as one
const FLATTEST = 0.25;
export const ABOVE = Math.PI / 2;

export const colorOf = (complexity) => COLORS[STEPS.filter((step) => complexity >= step).length];

export function shade(color, by) {
  return `#${[1, 3, 5].map((at) => Math.round(parseInt(color.slice(at, at + 2), 16) * by).toString(16).padStart(2, "0")).join("")}`;
}

const byName = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

// Changed often and complex: what to look at first. The same order as `sophon-cli map`.
export function hottest(files) {
  const heat = (file) => file.commits * Math.sqrt(file.complexity);
  return [...files].sort((a, b) => heat(b) - heat(a) || b.complexity - a.complexity || byName(a.path, b.path));
}

// The plan of the city: { root, blocks, grounds }. A block is { file, x, y, w, h, tall }.
export function plan(files, name) {
  const drawn = [...files].sort((a, b) => b.lines - a.lines || byName(a.path, b.path)).slice(0, MAX_BLOCKS);
  const most = drawn.reduce((top, file) => Math.max(top, file.commits), 1);
  const city = { root: null, blocks: [], grounds: [] };

  const place = (node, x, y, w, h, depth) => {
    const gap = Math.min(node.file ? 0.12 : Math.max(0.25, 0.8 - depth * 0.25), w / 5, h / 5);
    const area = { x: x + gap, y: y + gap, w: w - 2 * gap, h: h - 2 * gap };
    if (node.file) {
      const block = { ...area, file: node.file, tall: 0.5 + (TALLEST * node.file.commits) / most };
      city.blocks.push(block);
      return { block };
    }
    const ground = { ...area, name: node.name, depth };
    city.grounds.push(ground);
    const children = [...node.children.values()].sort((a, b) => b.weight - a.weight || byName(a.name, b.name));
    return { ground, inside: split(children, area.x, area.y, area.w, area.h, depth + 1) };
  };

  // Halves the ground by weight until every node has its own piece. The halves are kept, because
  // from any side one of them is wholly behind the other: that gives the order to draw in.
  const split = (nodes, x, y, w, h, depth) => {
    if (!nodes.length) return null;
    if (nodes.length === 1) return place(nodes[0], x, y, w, h, depth);
    const total = nodes.reduce((sum, node) => sum + node.weight, 0);
    let count = 1;
    let first = nodes[0].weight;
    while (count < nodes.length - 1 && first + nodes[count].weight / 2 < total / 2) first += nodes[count++].weight;
    const share = first / total;
    const [one, two] = [nodes.slice(0, count), nodes.slice(count)];
    if (w >= h) return { across: true, one: split(one, x, y, w * share, h, depth), two: split(two, x + w * share, y, w * (1 - share), h, depth) };
    return { across: false, one: split(one, x, y, w, h * share, depth), two: split(two, x, y + h * share, w, h * (1 - share), depth) };
  };

  city.root = place(tree(drawn, name), -HALF, -HALF, 2 * HALF, 2 * HALF, 0);
  return city;
}

function tree(files, name) {
  const root = { name, children: new Map(), weight: 0 };
  for (const file of files) {
    let folders = file.path.split("/");
    let last = folders.pop();
    if (folders.length > MAX_DEPTH) {
      last = [...folders.slice(MAX_DEPTH), last].join("/");
      folders = folders.slice(0, MAX_DEPTH);
    }
    const weight = Math.max(file.lines, 25);
    let node = root;
    node.weight += weight;
    for (const folder of folders) {
      const key = `${folder}/`; // keeps a folder apart from a file that had its name before
      if (!node.children.has(key)) node.children.set(key, { name: folder, children: new Map(), weight: 0 });
      node = node.children.get(key);
      node.weight += weight;
    }
    node.children.set(last, { name: last, file, weight });
  }
  return root;
}

// Calls draw(ground, null) and draw(null, block) for everything, the farthest first.
export function farthestFirst(node, yaw, draw) {
  if (!node) return;
  if (node.block) return void draw(null, node.block);
  if (node.ground) {
    draw(node.ground, null);
    return void farthestFirst(node.inside, yaw, draw);
  }
  const oneIsBehind = (node.across ? Math.sin(yaw) : Math.cos(yaw)) > 0;
  farthestFirst(oneIsBehind ? node.one : node.two, yaw, draw);
  farthestFirst(oneIsBehind ? node.two : node.one, yaw, draw);
}

export const firstLook = () => ({ yaw: 0.7, pitch: 0.62, zoom: 1, x: 0, y: 0 });

// Where a point of the city is on a canvas of that size.
export function lens(look, width, height) {
  const [sin, cos] = [Math.sin(look.yaw), Math.cos(look.yaw)];
  const [low, high] = [Math.sin(look.pitch), Math.cos(look.pitch)];
  const scale = Math.min(width / 145, height / 125) * look.zoom;
  const [middle, base] = [width / 2 + look.x, height / 2 + look.y + (TALLEST / 2) * high * scale];
  return (x, y, z = 0) => [middle + (x * cos - y * sin) * scale, base + ((x * sin + y * cos) * low - z * high) * scale];
}

export function turned(look, dx, dy) {
  return { ...look, yaw: (look.yaw + dx) % (2 * Math.PI), pitch: Math.min(ABOVE, Math.max(FLATTEST, look.pitch + dy)) };
}

// Zooms so that what is under (x, y), seen from the middle of the canvas, stays there.
export function zoomed(look, by, x = 0, y = 0) {
  const zoom = Math.min(12, Math.max(0.6, look.zoom * by));
  const ratio = zoom / look.zoom;
  return { ...look, zoom, x: x + (look.x - x) * ratio, y: y + (look.y - y) * ratio };
}

// The sides of a block that can be seen, and its roof last: [points, how much light it gets].
export function faces(block, look, at) {
  const { x, y, w, h, tall } = block;
  const corners = [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
  const [sin, cos] = [Math.sin(look.yaw), Math.cos(look.yaw)];
  const seen = [-cos, sin, cos, -sin]; // how much each side faces the viewer
  const out = [];
  if (look.pitch < ABOVE) {
    seen.forEach((facing, from) => {
      if (facing <= 1e-6) return;
      const [a, b] = [corners[from], corners[(from + 1) % 4]];
      out.push([[at(...a), at(...b), at(...b, tall), at(...a, tall)], from % 2 ? 0.62 : 0.8]);
    });
  }
  out.push([corners.map((corner) => at(...corner, tall)), 1]);
  return out;
}

export function covers(points, x, y) {
  let within = false;
  points.forEach(([ax, ay], at) => {
    const [bx, by] = points[(at + points.length - 1) % points.length];
    if (ay > y !== by > y && x < ((bx - ax) * (y - ay)) / (by - ay) + ax) within = !within;
  });
  return within;
}
