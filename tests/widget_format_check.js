const fs=require('fs');const src=fs.readFileSync(process.argv[2],'utf8');
const a=src.indexOf('  function esc(s)'), b=src.indexOf('  // ---------- styles');
eval(src.slice(a,b).replace(/function format\(text\)/,'format=function(text)').replace(/function ltrRuns/,'ltrRuns=function'));
for (const x of ["טלפון: +972 8-854-8111.","שעות: א'-ה' 08:00-16:00.","משרד 08-8548101/3 או 052-123-4567","מייל info_x@kannot.org.il","ב-4/12/16 היו 2024 תלמידים, +5 נקודות","**מוקד:** *2345 או 1-800-200-300"]) console.log(format(x));
