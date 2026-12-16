.haze{position:fixed;inset:0;z-index:-1;pointer-events:none;background:radial-gradient(ellipse 30% 60% at 0% 50%,#8f7bff1c,transparent),radial-gradient(ellipse 30% 60% at 100% 50%,#8f7bff1c,transparent)}
.col{position:fixed;top:50%;transform:translateY(-50%);width:244px;display:flex;flex-direction:column;gap:12px;pointer-events:none;user-select:none;color:#f1edff;font:300 13px "Segoe UI Variable Display","Segoe UI",system-ui,sans-serif;zoom:var(--z,1)}
.col.l{left:34px}.col.r{right:34px}
.glass{position:relative;padding:18px 20px;border-radius:18px;background:linear-gradient(155deg,#ffffff16,#ffffff06 55%,#ffffff0b);backdrop-filter:blur(26px) saturate(140%);box-shadow:inset 0 0 0 1px #ffffff12,inset 1px 1px 0 #ffffff4a,inset -1px -1px 0 #ffffff1c,0 24px 50px #000a;transition:box-shadow .6s}
.glass::before{content:"";position:absolute;inset:0;border-radius:inherit;background:radial-gradient(160px circle at var(--mx,-99px) var(--my,-99px),#ffffff1c,transparent);pointer-events:none}
.lit{box-shadow:inset 0 0 0 1px #d8ccff90,inset 1px 1px 0 #fff,0 0 34px #a894ff44,0 24px 50px #000a}
.label{font-size:10.500px;font-weight:500;letter-spacing:.22em;text-transform:uppercase;opacity:.5}
.big{font-size:60px;font-weight:200;line-height:1;letter-spacing:-.03em;font-variant-numeric:tabular-nums}
.mid{font-size:30px;font-weight:200;line-height:1}
.split{display:flex;justify-content:space-between;align-items:baseline}
.gauge{--w:0%;position:relative;height:16px;margin-top:14px;background:repeating-linear-gradient(90deg,#ffffff2e 0 1px,transparent 1px 6px)}
.gauge i{position:absolute;inset:0;width:var(--w);background:repeating-linear-gradient(90deg,#e8deff 0 1px,transparent 1px 6px);transition:width .9s cubic-bezier(.2,.9,.2,1)}
.gauge::after{content:"";position:absolute;left:var(--w);top:-4px;bottom:-4px;width:2px;margin-left:-1px;background:#fff;box-shadow:0 0 12px #c9b8ff;transition:left .9s cubic-bezier(.2,.9,.2,1)}
.low i{background:repeating-linear-gradient(90deg,#ff8a99 0 1px,transparent 1px 6px)}
.charging i{animation:breathe 1.8s ease-in-out infinite}@keyframes breathe{50%{opacity:.45}}
.gap{height:22px}
.row{display:flex;align-items:center;justify-content:space-between;padding:10px 0;border-bottom:1px solid #ffffff12}.row:last-child{border:0;padding-bottom:0}.row:first-child{padding-top:0}
.row span{min-width:0;margin-left:auto;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;text-align:right;opacity:.55;transition:.5s}
.row u{flex:none;order:3;width:6px;height:6px;margin-left:12px;border-radius:50%;background:#ffffff26;transition:.6s}
.on span{opacity:.95}.on u{background:#d8ccff;box-shadow:0 0 10px 1px #b9a4ff}
.track{margin:14px 0 4px;font-size:17px;font-weight:300;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.wave{height:30px;margin-top:12px}.wave path{fill:none;stroke:#e1d7ff;stroke-width:1.2;stroke-linecap:round}
#caption{width:min(720px,calc(100vw - 640px));min-width:320px}