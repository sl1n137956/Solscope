type Palette = readonly [string, string, string, string];

const ember: Palette = ["#d97656", "#ffc198", "#591f32", "#ffdbab"];
const orchid: Palette = ["#a474ec", "#d8b4ff", "#382458", "#f4a4de"];
const citron: Palette = ["#a2ca65", "#daf2a0", "#233b2a", "#f7da8f"];
const glacial: Palette = ["#55c5ae", "#a3f0cd", "#21484b", "#d7ffe8"];
const rose: Palette = ["#d886ab", "#ffe0d9", "#512e4c", "#ff91b9"];
const solar: Palette = ["#e4a45a", "#ffd889", "#5b3731", "#fff1bd"];
const ocean: Palette = ["#5787d6", "#a5cafa", "#253757", "#abf5f3"];

type Sprite = { palette: Palette; rows: string[] };

// Each character is one 2px texel. A dot leaves the tile background visible.
const sprites: Record<string, Sprite> = {
  MOCHI: { palette: rose, rows: [
    "...........", "..1.....1..", ".121...121.", ".122111221.",
    ".122222221.", ".132222231.", ".142232241.", "..1222221..",
    "...11111...", "...........",
  ] },
  GECKO: { palette: glacial, rows: [
    "...........", "..22...22..", ".2112.2112.", ".213222312.",
    "..1111111..", "...21412...", "...1111..1.", "....11...1.",
    "..1.11111..", "...1.......",
  ] },
  TOAD: { palette: orchid, rows: [
    "...........", "...22.22...", "..2112112..", ".213111312.",
    ".111111111.", ".241333142.", ".111111111.", "..2222222..",
    ".11.....11.", "...........",
  ] },
  NEON: { palette: orchid, rows: [
    "...........", "..11...11..", ".1441.1441.", ".14112141..",
    "..12222211.", "..12323221.", "...1222221.", "..1.11311..",
    ".1.....1...", "..111......",
  ] },
  PUG: { palette: solar, rows: [
    "...........", "...44444...", "..4222224..", ".421111124.",
    ".423212324.", ".423333324.", ".422333224.", "..4222224..",
    "...44444...", "....131....",
  ] },
  BENTO: { palette: ember, rows: [
    "...........", ".111111111.", ".122222221.", ".124242421.",
    ".122222221.", ".133333331.", ".132242231.", ".133333331.",
    "..1111111..", "...........",
  ] },
  RFROG: { palette: citron, rows: [
    "...........", "..22...22..", ".2132.2312.", ".111111111.",
    ".111111111.", ".141333141.", ".111111111.", "..2222222..",
    ".111...111.", "...........",
  ] },
  CAPY: { palette: solar, rows: [
    "...........", "......1.1..", ".....12121.", "..11122221.",
    ".112223222.", ".122222223.", ".122222221.", ".111111111.",
    "..1....1...", "...........",
  ] },
  LLAMA: { palette: orchid, rows: [
    "...........", ".....1.1...", ".....2.2...", "....12222..",
    "....124444.", "....12211..", ".11112.....", ".12221.....",
    "..1.1......", "...........",
  ] },
  FINCH: { palette: solar, rows: [
    "...........", "......4....", ".....42....", "....2222...",
    "....23224..", "..122222...", ".1222222...", "..12221....",
    "....11.....", "...1..1....",
  ] },
  MISO: { palette: solar, rows: [
    "...........", ".....44....", "...442...4.", "..421......",
    "..421......", "..421....4.", "..4211.....", "...422221..",
    "....4444...", "...........",
  ] },
  PAWS: { palette: rose, rows: [
    "...........", "...22.22...", ".1.22.22.1.", ".11.....11.",
    "....111....", "...12221...", "..1222221..", "..1222221..",
    "...11111...", "...........",
  ] },
  COMET: { palette: ember, rows: [
    "...........", ".......44..", ".....4424..", ".....4241..",
    "....4421...", "...4411....", "..44.1.....", ".4.1.......",
    ".1.........", "...........",
  ] },
  KIWI: { palette: citron, rows: [
    "...........", "...11111...", "..1222221..", ".123232321.",
    ".122444221.", ".123444321.", ".122222221.", "..1232321..",
    "...11111...", "...........",
  ] },
  TUNA: { palette: ocean, rows: [
    "...........", ".....1.....", "..11111..1.", ".122222111.",
    ".232222222.", ".122222111.", "..11111..1.", ".....1.....",
    "...........", "...........",
  ] },
  CRUMB: { palette: solar, rows: [
    "...........", "...11111...", "..1222221..", ".12232221..",
    ".12322221..", ".122232221.", ".122222321.", "..1322221..",
    "...11111...", "...........",
  ] },
  SQUID: { palette: glacial, rows: [
    "...........", "....111....", "...12221...", "..1222221..",
    "..1322231..", "..1222221..", "...12121...", "..1.1.1.1..",
    "..1.1.1.1..", "...........",
  ] },
  DUSK: { palette: ember, rows: [
    "...........", "..1.....1..", ".121111121.", ".112222211.",
    ".132222231.", ".122333221.", "..1233321..", "...11111...",
    "...........", "...........",
  ] },
  SPROUT: { palette: citron, rows: [
    "...........", "........21.", "..2....221.", ".121..221..",
    "..111221...", "....11.....", ".....1.....", "..1111111..",
    "...11111...", "....111....",
  ] },
  MOTH: { palette: orchid, rows: [
    "...........", ".11.....11.", ".122...221.", ".1221.1221.",
    "..1221221..", ".122131221.", ".111131111.", "..11.3.11..",
    "...........", "...........",
  ] },
};

const pixelsBySymbol = new Map(
  Object.entries(sprites).map(([symbol, { palette, rows }]) => {
    const shadows = rows.flatMap((row, y) =>
      Array.from(row).flatMap((pixel, x) =>
        pixel === "." ? [] : [`${x * 2}px ${y * 2}px 0 ${palette[Number(pixel) - 1]}`],
      ),
    );
    return [symbol, { shadows: shadows.join(", "), tone: palette[0] }];
  }),
);

const fallbackTones = [orchid[0], glacial[0], ocean[0], citron[0], rose[0], solar[0]];

export function TokenAvatar({ symbol, demo = false }: { symbol: string; demo?: boolean }) {
  const normalized = symbol.toUpperCase();
  const letters = Array.from(normalized);
  const initials = letters.slice(0, 2).join("") || "?";
  const hash = letters.reduce((value, letter) => (value * 31 + letter.codePointAt(0)!) >>> 0, 0);
  const sprite = demo ? pixelsBySymbol.get(normalized) : undefined;
  const tone = sprite?.tone ?? fallbackTones[hash % fallbackTones.length];

  return (
    <span
      aria-hidden="true"
      style={{
        alignItems: "center",
        backgroundColor: `${tone}1f`,
        border: `1px solid ${tone}3d`,
        borderRadius: 8,
        boxSizing: "border-box",
        boxShadow: "inset 0 1px rgba(255,255,255,.035)",
        color: tone,
        display: "inline-flex",
        flex: "0 0 34px",
        font: "600 11px/1 var(--font-mono, monospace)",
        height: 34,
        justifyContent: "center",
        width: 34,
      }}
    >
      {sprite ? (
        <span style={{ position: "relative", width: 22, height: 20 }}>
          <span
            style={{
              position: "absolute",
              top: 0,
              left: 0,
              width: 2,
              height: 2,
              boxShadow: sprite.shadows,
            }}
          />
        </span>
      ) : initials}
    </span>
  );
}

export default TokenAvatar;
