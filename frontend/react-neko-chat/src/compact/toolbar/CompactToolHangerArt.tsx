// 挂件的画：晴窗是她从毛线球里抽出的一根线，星辉是一张星图。
// 两样都画出来，显哪一样由样式变量定（--nk-hang-yarn / --nk-hang-chart），换主题不经过脚本、圆钮不挪。
// 线和星是画在底下的一整张，不跟着圆钮走：换位置时是圆钮在线上、在星底下挪。
import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { prefersReducedMotion, readCompactMotionMs } from '../compactMotion';
import {
  getCompactToolbarLayout,
  getStarPath,
  getToolbarChart,
  getToolbarStagger,
  getToolbarYarn,
  type CompactToolbarLayout,
  type ToolbarYarnStrand,
} from './compactToolbarGeometry';

export type CompactToolHangerPhase = 'closed' | 'opening' | 'open' | 'closing';

type ArtProps = {
  layout: CompactToolbarLayout;
  litIndex: number;
  justLit: boolean;
  phase: CompactToolHangerPhase;
};

let maskSequence = 0;

function YarnStrand({ strand }: { strand: ToolbarYarnStrand }) {
  return (
    <>
      <path className="compact-tool-yarn-shade" d={strand.d} transform="translate(0 2.5)" />
      <path className="compact-tool-yarn-core" d={strand.d} />
      {strand.light ? <path className="compact-tool-yarn-twist" d={strand.light} /> : null}
      {strand.pink ? <path className="compact-tool-yarn-twist compact-tool-yarn-twist-pink" d={strand.pink} /> : null}
    </>
  );
}

function YarnArt({ layout, phase, part }: { layout: CompactToolbarLayout; phase: CompactToolHangerPhase; part: 'under' | 'over' }) {
  const [maskId] = useState(() => `compact-tool-reel-${(maskSequence += 1)}`);
  const yarn = useMemo(() => getToolbarYarn(layout), [layout]);
  if (part === 'over' && !yarn.lead) return null;
  // 线放出来、卷回去：蒙版里是同一条路径（从球开始）一笔画出来或者收回去，线头就沿着线走，不是整张横着擦
  const reeling = phase === 'opening' || phase === 'closing';
  return (
    <svg className={`compact-tool-art compact-tool-yarn compact-tool-art-${part}`} width="1" height="1" focusable="false">
      {reeling ? (
        <mask
          id={maskId}
          maskUnits="userSpaceOnUse"
          x={yarn.maskBox.left}
          y={yarn.maskBox.top}
          width={yarn.maskBox.width}
          height={yarn.maskBox.height}
        >
          <path className="compact-tool-yarn-reel" d={yarn.whole} pathLength={1} />
        </mask>
      ) : null}
      <g mask={reeling ? `url(#${maskId})` : undefined}>
        {part === 'over' ? (yarn.lead ? <YarnStrand strand={yarn.lead} /> : null) : (
          <>
            <YarnStrand strand={yarn.main} />
            {yarn.knots.map((knot, index) => (
              <circle key={index} className="compact-tool-yarn-knot" cx={knot.x.toFixed(1)} cy={knot.y.toFixed(1)} r="2.9" />
            ))}
          </>
        )}
      </g>
      {part === 'under' ? yarn.pins.map((pin, index) => (
        <g key={index} className="compact-tool-yarn-pin" data-end={index === 0 ? 'near' : 'far'}>
          <path className="compact-tool-yarn-pin-rim" d={getStarPath(pin.x, pin.y, 8)} />
          <path className="compact-tool-yarn-pin-core" d={getStarPath(pin.x, pin.y, 5.6)} />
        </g>
      )) : null}
    </svg>
  );
}

function ChartArt({ layout, litIndex }: { layout: CompactToolbarLayout; litIndex: number }) {
  const chart = useMemo(() => getToolbarChart(layout, litIndex), [layout, litIndex]);
  return (
    <svg className="compact-tool-art compact-tool-chart compact-tool-art-under" width="1" height="1" focusable="false">
      {chart.segments.map((segment, index) => (
        <g key={index} style={{ '--hang-k': getToolbarStagger(segment.order, layout.cols).toFixed(2) } as CSSProperties}>
          {segment.lit ? <path className="compact-tool-chart-line-glow" d={segment.d} /> : null}
          <path
            className={`compact-tool-chart-line${segment.lit ? ' is-lit' : ''}${segment.dashed ? ' is-dashed' : ''}${segment.drawn ? ' is-drawn' : ''}`}
            d={segment.d}
            pathLength={segment.drawn ? 1 : undefined}
          />
        </g>
      ))}
      {chart.dust.map((dot, index) => (
        <circle
          key={`dust-${index}`}
          className="compact-tool-chart-dust"
          cx={dot.x.toFixed(1)}
          cy={dot.y.toFixed(1)}
          r={dot.r}
          fillOpacity={index % 3 ? 0.55 : 0.8}
        />
      ))}
      {chart.strays.map((star, index) => (
        <path key={`stray-${index}`} className="compact-tool-chart-dust" d={getStarPath(star.x, star.y, star.r)} fillOpacity={0.45} />
      ))}
      {chart.stars.map(star => (
        <path
          key={`star-${star.col}`}
          className="compact-tool-chart-star"
          d={getStarPath(star.x, star.y, star.r)}
          data-col={star.col}
          style={{ '--hang-k': getToolbarStagger(star.col, layout.cols).toFixed(2) } as CSSProperties}
        />
      ))}
    </svg>
  );
}

// 点亮的那颗星画在最上面一层：光晕、实心金星、迸出来的两颗小星点
function LitStarArt({ layout, litIndex, justLit }: { layout: CompactToolbarLayout; litIndex: number; justLit: boolean }) {
  const star = useMemo(() => getToolbarChart(layout, litIndex).litStar, [layout, litIndex]);
  if (!star) return null;
  return (
    <svg className="compact-tool-art compact-tool-chart compact-tool-art-over" width="1" height="1" focusable="false">
      <g
        className={`compact-tool-lit-star${justLit ? ' is-just-lit' : ''}`}
        style={{ '--hang-ox': `${star.x.toFixed(1)}px`, '--hang-oy': `${star.y.toFixed(1)}px` } as CSSProperties}
      >
        <circle className="compact-tool-lit-star-glow" cx={star.x} cy={star.y} r="12" />
        <g className="compact-tool-lit-star-body">
          <path className="compact-tool-lit-star-outer" d={getStarPath(star.x, star.y, star.r)} />
          <path className="compact-tool-lit-star-core" d={getStarPath(star.x, star.y, 6)} />
        </g>
        <path
          className="compact-tool-lit-star-spark"
          d={getStarPath(star.x + 16, star.y - 8, 3)}
          style={{ '--hang-dx': '-16px', '--hang-dy': '8px' } as CSSProperties}
        />
        <path
          className="compact-tool-lit-star-spark"
          d={getStarPath(star.x - 14, star.y + 6, 2.3)}
          style={{ '--hang-dx': '14px', '--hang-dy': '-6px' } as CSSProperties}
        />
      </g>
    </svg>
  );
}

type ArtLayer = { key: number; layout: CompactToolbarLayout };

function isSameShape(a: CompactToolbarLayout, b: CompactToolbarLayout) {
  return a.direction === b.direction && a.cols === b.cols && a.twoRows === b.twoRows && a.count === b.count;
}

// 摆法变了（几颗、几排、往哪边长）：新的先显出来、旧的后退下去，中间不留空。
// 只是跟着条变宽、变窄、让开一点，形状还是那个：直接换，不叠两张
export default function CompactToolHangerArt({ layout, litIndex, justLit, phase }: ArtProps) {
  const sequenceRef = useRef(0);
  const [layers, setLayers] = useState<{ current: ArtLayer; leaving: ArtLayer | null }>(() => ({
    current: { key: 0, layout },
    leaving: null,
  }));
  let { current, leaving } = layers;
  if (current.layout !== layout) {
    const swap = phase !== 'opening' && !isSameShape(current.layout, layout) && !prefersReducedMotion();
    if (swap) {
      sequenceRef.current += 1;
      leaving = current;
      current = { key: sequenceRef.current, layout };
    } else {
      current = { ...current, layout };
    }
    setLayers({ current, leaving });
  }
  // 旧的那张退下去的这一小会儿，条可能还在被拉着变宽变窄：旧摆法照着现在的条重算，线的两头才不会落在半空
  const leavingLayout = useMemo(() => {
    if (!leaving) return null;
    const old = leaving.layout;
    if (old.direction !== layout.direction || (old.width === layout.width && old.glassEdge === layout.glassEdge)) return old;
    return getCompactToolbarLayout({ ...layout.input, count: old.count, cols: Math.max(1, old.cols) });
  }, [layout, leaving]);
  const leavingKey = leaving?.key ?? null;
  useEffect(() => {
    if (leavingKey === null) return undefined;
    const timer = window.setTimeout(() => {
      setLayers(state => (state.leaving?.key === leavingKey ? { ...state, leaving: null } : state));
    }, readCompactMotionMs('--nk-t-base', 360) * 1.4 + 30);
    return () => window.clearTimeout(timer);
  }, [leavingKey]);

  return (
    <div className="compact-tool-art-layers" aria-hidden="true" data-direction={layout.direction}>
      {[leaving, current].map((layer) => {
        if (!layer) return null;
        const shape = layer === leaving ? leavingLayout ?? layer.layout : layer.layout;
        return (
          <div
            key={layer.key}
            className={`compact-tool-art-layer${layer === leaving ? ' is-leaving' : leaving ? ' is-entering' : ''}`}
          >
            <YarnArt layout={shape} phase={phase} part="under" />
            <YarnArt layout={shape} phase={phase} part="over" />
            <ChartArt layout={shape} litIndex={layer === current ? litIndex : -1} />
            {layer === current && litIndex >= 0 ? (
              <LitStarArt layout={shape} litIndex={litIndex} justLit={justLit} />
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
