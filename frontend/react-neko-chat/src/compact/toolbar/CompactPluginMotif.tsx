// 与插件管理（PluginCardMotif.vue）共享同一份 30 款双态贴纸目录（frontend/shared/plugin-motifs）。
// 通过 --nk-refract-opacity 纯 CSS 联动晴窗（双色瓷感纸雕）与星辉（星图手绘细线），不写硬编码色值。
import { useId } from 'react';
import {
  PLUGIN_CARD_PAPERCUT_MOTIFS,
  resolvePluginCardMotif,
  type MotifId,
} from '../../../../shared/plugin-motifs';

export type CompactPluginMotifProps = {
  pluginId: string;
  motifId?: MotifId | string;
  className?: string;
};

export function CompactPluginMotif({
  pluginId,
  motifId,
  className,
}: CompactPluginMotifProps) {
  const reactId = useId();
  const safeMaskId = `nk-cpm-${reactId.replace(/[^A-Za-z0-9_-]/g, '')}`;
  const spec = resolvePluginCardMotif(pluginId, motifId);
  const paperCutSpec = PLUGIN_CARD_PAPERCUT_MOTIFS[spec.id];
  const hasMask = Boolean(
    paperCutSpec.maskFill?.length
    || paperCutSpec.maskStrokes?.length
    || paperCutSpec.maskCircles?.length,
  );

  return (
    <span
      className={`compact-plugin-motif compact-plugin-motif--${spec.id}${className ? ` ${className}` : ''}`}
      data-motif-id={spec.id}
      aria-hidden="true"
    >
      {/* 晴窗（日间）层：双色瓷感纸雕色块（--nk-refract-opacity = .78 时显影） */}
      <svg
        className="compact-plugin-motif__svg compact-plugin-motif__layer--day"
        viewBox="0 0 140 120"
        focusable="false"
        aria-hidden="true"
      >
        {hasMask ? (
          <defs>
            <mask id={safeMaskId} maskUnits="userSpaceOnUse" x="0" y="0" width="140" height="120">
              <rect x="0" y="0" width="140" height="120" fill="white" />
              {paperCutSpec.maskFill?.map((d, idx) => (
                <path key={`mf${idx}`} d={d} fill="black" />
              ))}
              {paperCutSpec.maskStrokes?.map((stroke, idx) => (
                <path
                  key={`ms${idx}`}
                  d={stroke[0]}
                  fill="none"
                  stroke="black"
                  strokeWidth={stroke[1]}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              ))}
              {paperCutSpec.maskCircles?.map((c, idx) => (
                <circle
                  key={`mc${idx}`}
                  cx={c[0]}
                  cy={c[1]}
                  r={c[2]}
                  fill={c[3] ?? 'black'}
                />
              ))}
            </mask>
          </defs>
        ) : null}
        <g transform={paperCutSpec.tx}>
          {paperCutSpec.rings?.map((ring, idx) => (
            <circle
              key={`dr${idx}`}
              className={ring[3]}
              cx={ring[0]}
              cy={ring[1]}
              r={ring[2]}
              strokeWidth={ring[4]}
            />
          ))}
          {paperCutSpec.paths.map((p, idx) => (
            <path
              key={`dp${idx}`}
              className={p[1]}
              d={p[0]}
              mask={p[2] && hasMask ? `url(#${safeMaskId})` : undefined}
              strokeWidth={p[3]}
            />
          ))}
          {paperCutSpec.rects?.map((r, idx) => (
            <rect
              key={`drc${idx}`}
              className={r[5]}
              x={r[0]}
              y={r[1]}
              width={r[2]}
              height={r[3]}
              rx={r[4]}
              transform={r[6]}
              mask={r[7] && hasMask ? `url(#${safeMaskId})` : undefined}
            />
          ))}
          {paperCutSpec.ellipses?.map((e, idx) => (
            <ellipse
              key={`de${idx}`}
              className={e[5]}
              cx={e[0]}
              cy={e[1]}
              rx={e[2]}
              ry={e[3]}
              transform={e[4]}
            />
          ))}
          {paperCutSpec.dots?.map((dot, idx) => (
            <circle
              key={`dd${idx}`}
              className={dot[3]}
              cx={dot[0]}
              cy={dot[1]}
              r={dot[2]}
            />
          ))}
        </g>
        {paperCutSpec.outerPaths?.map((p, idx) => (
          <path key={`dop${idx}`} className={p[1]} d={p[0]} />
        ))}
        {paperCutSpec.outerDots?.map((dot, idx) => (
          <circle
            key={`dod${idx}`}
            className={dot[3]}
            cx={dot[0]}
            cy={dot[1]}
            r={dot[2]}
          />
        ))}
      </svg>

      {/* 星辉（夜间）层：极简星图手绘细线金丝（--nk-refract-opacity = 0 时显影） */}
      <svg
        className="compact-plugin-motif__svg compact-plugin-motif__layer--night"
        viewBox="0 0 122 104"
        fill="none"
        focusable="false"
        aria-hidden="true"
      >
        <g transform={spec.tx}>
          {spec.paths.map((p, idx) => (
            <path
              key={`p${idx}`}
              className={p[1]}
              d={p[0]}
              transform={p[2]}
            />
          ))}
          {spec.rects?.map((r, idx) => (
            <rect
              key={`r${idx}`}
              className={r[5]}
              x={r[0]}
              y={r[1]}
              width={r[2]}
              height={r[3]}
              rx={r[4]}
              transform={r[6]}
            />
          ))}
          {spec.ellipses?.map((e, idx) => (
            <ellipse
              key={`e${idx}`}
              className={e[4]}
              cx={e[0]}
              cy={e[1]}
              rx={e[2]}
              ry={e[3]}
              transform={e[5]}
            />
          ))}
          {spec.circles?.map((c, idx) => (
            <circle
              key={`c${idx}`}
              className={c[3]}
              cx={c[0]}
              cy={c[1]}
              r={c[2]}
            />
          ))}
        </g>
        {spec.outerPaths?.map((p, idx) => (
          <path
            key={`op${idx}`}
            className={p[1]}
            d={p[0]}
            transform={p[2]}
          />
        ))}
        {spec.outerCircles?.map((c, idx) => (
          <circle
            key={`oc${idx}`}
            className={c[3]}
            cx={c[0]}
            cy={c[1]}
            r={c[2]}
          />
        ))}
      </svg>
    </span>
  );
}
