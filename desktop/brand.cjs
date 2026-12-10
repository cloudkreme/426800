const fs = require('node:fs');
const ResEdit = require('resedit');

const [exePath, icoPath] = process.argv.slice(2);
const exe = ResEdit.NtExecutable.from(fs.readFileSync(exePath), { ignoreCert: true });
const resources = ResEdit.NtExecutableResource.from(exe);
const icons = ResEdit.Data.IconFile.from(fs.readFileSync(icoPath)).icons.map(item => item.data);
const groups = ResEdit.Resource.IconGroupEntry.fromEntries(resources.entries);
if (!groups.length || !icons.length) throw Error('Missing Windows icon resources');
for (const { id, lang } of groups) {
  ResEdit.Resource.IconGroupEntry.replaceIconsForResource(resources.entries, id, lang, icons);
}
resources.outputResource(exe);
fs.writeFileSync(exePath, Buffer.from(exe.generate()));
