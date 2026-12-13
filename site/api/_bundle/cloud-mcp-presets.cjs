'use strict';

const { randomUUID } = require('node:crypto');
const mode = { type:'string', enum:['normal','brutal'] };
const presetId = { type:'string', pattern:'^[A-Za-z0-9_-]{1,64}$' };
const group = { type:'integer', minimum:1, maximum:10000, description:'One-based group position in presets_list.' };
const position = {type:'integer',minimum:1,maximum:10000,description:'New one-based position.'};
const color = {type:'string',pattern:'^#[0-9a-fA-F]{6}$',description:'Group color in #RRGGBB format.'};
const name = { type:'string', minLength:1, maxLength:80 };
const revision = { type:'string', pattern:'^[a-f0-9]{32}$', description:'Copy the revision from the latest presets_list.' };
const prefixes = { type:'array', minItems:1, maxItems:100, items:{type:'string',pattern:'^[a-z]{1,7}$'} };
const target = { mode, presetId };
const removeTarget = { type:'object', properties:{...target, group}, required:['mode','presetId'], additionalProperties:false };
const palette = ['#22c55e','#ff3d71','#ffe033','#69a8ff','#c08a5a','#ff8a1f','#22d3ee','#b8e61a','#f1f5f9','#7c8aa5'];

function makeTool(toolName, description, properties, required, destructiveHint = false) {
  return { name:toolName, description, inputSchema:{type:'object',properties:{revision,...properties},required:['revision',...required],additionalProperties:false},
    annotations:{readOnlyHint:false,destructiveHint,openWorldHint:false} };
}
const presetTools = [
  makeTool('preset_create','Create an empty preset in the specified mode.',{mode,name},['mode','name']),
  makeTool('preset_update','Rename a preset or make it active for its mode.',{...target,name,activate:{type:'boolean'}},['mode','presetId']),
  makeTool('preset_delete','Delete one preset with its groups. Each mode keeps at least one preset.',target,['mode','presetId'],true),
  makeTool('preset_group_create','Create an empty group at the requested position, or append when position is omitted. Color is optional.',{...target,name,position,color},['mode','presetId','name']),
  makeTool('preset_group_update','Rename, enable or disable, recolor, reset the color to the default palette, or move a group to a numbered position.',{...target,group,name,enabled:{type:'boolean'},color,resetColor:{type:'boolean'},position},['mode','presetId','group']),
  makeTool('preset_group_delete','Delete one group and its trap memberships from the preset.',{...target,group},['mode','presetId','group'],true),
  makeTool('preset_traps_add','Add trap prefixes to a group. Reject prefixes already in another group; use preset_traps_move to move them.',{...target,group,prefixes},['mode','presetId','group','prefixes']),
  makeTool('preset_trap_reorder','Move one trap to a numbered position within its existing group.',{
    ...target,group,prefix:prefixes.items,position
  },['mode','presetId','group','prefix','position']),
  makeTool('preset_traps_move','Move trap prefixes between groups in the same preset.',{...target,group,toGroup:group,prefixes},['mode','presetId','group','toGroup','prefixes'],true),
  makeTool('preset_traps_remove','Remove prefixes from the specified presets. Set blacklistedOnly when the user only wants blacklisted prefixes removed. Omit group to remove the matching prefixes from all groups in that preset.',{
    targets:{type:'array',minItems:1,maxItems:30,items:removeTarget}, prefixes, blacklistedOnly:{type:'boolean'}
  },['targets','prefixes'],true)
];

function validValue(schema, value) {
  if (schema.type === 'object') {
    return !!value && typeof value === 'object' && !Array.isArray(value) &&
      schema.required.every(key => Object.hasOwn(value,key)) &&
      Object.entries(value).every(([key, child]) => Object.hasOwn(schema.properties,key) && validValue(schema.properties[key],child));
  }
  if (schema.type === 'array') {
    return Array.isArray(value) && value.length >= schema.minItems && value.length <= schema.maxItems &&
      value.every(child => validValue(schema.items,child));
  }
  if (schema.type === 'boolean') return typeof value === 'boolean';
  if (schema.type === 'integer') return Number.isInteger(value) && value >= schema.minimum && value <= schema.maximum;
  return typeof value === 'string' && (!schema.enum || schema.enum.includes(value)) &&
    (!schema.pattern || new RegExp(schema.pattern).test(value)) &&
    (!schema.minLength || (value.trim().length >= schema.minLength && value.length <= schema.maxLength));
}
function validatePresetTool(tool, args) {
  return validValue(tool.inputSchema,args);
}

function findPreset(presets, {mode, presetId}) {
  const set = presets[mode], item = set?.list?.find(preset => preset.id === presetId);
  if (!item) throw Error('Preset tidak ditemukan. Gunakan presets_list untuk melihat ID terbaru.');
  return {set,item};
}
function findGroup(preset, number) {
  const result = preset.groups[number - 1];
  if (!result) throw Error('Grup tidak ditemukan. Gunakan posisi dari presets_list.');
  return result;
}
function removeMembers(group, prefixes, mode, presetId, position, edits) {
  group.suffixes = group.suffixes.filter(prefix => {
    if (!prefixes.has(prefix)) return true;
    edits.push({mode,presetId,group:position,prefix});
    if (group.pin) delete group.pin[prefix];
    return false;
  });
}
function editPresets(source, operation, args, blacklist = []) {
  const presets = structuredClone(source);
  if (operation === 'preset_create') {
    const set = presets[args.mode] ??= {active:null,list:[]};
    const item = {id:randomUUID(),name:args.name.trim(),groups:[]};
    set.list.push(item);
    set.active ||= item.id;
    return {presets, result:{preset:item}};
  }
  if (operation === 'preset_traps_remove') {
    const wanted = new Set(args.prefixes);
    const skipped = args.blacklistedOnly ? [...wanted].filter(prefix => !blacklist.includes(prefix)) : [];
    skipped.forEach(prefix => wanted.delete(prefix));
    const removed = [];
    for (const target of args.targets) {
      const {item} = findPreset(presets,target);
      if (target.group) {
        removeMembers(findGroup(item,target.group),wanted,target.mode,item.id,target.group,removed);
      } else {
        item.groups.forEach((group,index) => removeMembers(group,wanted,target.mode,item.id,index + 1,removed));
      }
    }
    const blacklisted = args.blacklistedOnly ? [...new Set(removed.map(edit => edit.prefix))] : [];
    return {presets, result:{removed, skippedNotBlacklisted:skipped}, blacklisted};
  }
  const {set,item} = findPreset(presets,args);
  if (operation === 'preset_update') {
    if (!args.name && args.activate !== true) throw Error('Tentukan nama atau aktifkan preset.');
    if (args.name) item.name = args.name.trim();
    if (args.activate) set.active = item.id;
    return {presets,result:{presetId:item.id,name:item.name,active:set.active === item.id}};
  }
  if (operation === 'preset_delete') {
    if (set.list.length <= 1) throw Error('Setiap mode harus memiliki minimal satu preset.');
    set.list = set.list.filter(preset => preset.id !== item.id);
    if (set.active === item.id) set.active = set.list[0].id;
    return {presets,result:{deletedPreset:item.id,activePreset:set.active}};
  }
  if (operation === 'preset_group_create') {
    const index = (args.position ?? item.groups.length + 1) - 1;
    if (index > item.groups.length) throw Error('Nomor posisi grup di luar rentang.');
    const colors = new Set(item.groups.map((group,index) => (group.color || palette[index % palette.length]).toLowerCase()));
    const color = args.color?.toLowerCase() ?? palette.find(candidate => !colors.has(candidate)) ?? palette[index % palette.length];
    const created = {name:args.name.trim(),color,suffixes:[]};
    item.groups.splice(index,0,created);
    return {presets,result:{group:index + 1,name:created.name,color}};
  }
  const group = findGroup(item,args.group);
  if (operation === 'preset_group_update') {
    const position = args.position ?? args.group;
    if (position > item.groups.length) throw Error('Nomor posisi grup di luar rentang.');
    if (args.color && args.resetColor) throw Error('Pilih warna baru atau reset warna.');
    if (!args.name && args.enabled === undefined && !args.color && !args.resetColor && args.position === undefined) {
      throw Error('Tentukan nama, status, warna, atau posisi grup.');
    }
    if (args.name) group.name = args.name.trim();
    if (args.enabled !== undefined) group.off = !args.enabled;
    if (args.color) group.color = args.color.toLowerCase();
    if (args.resetColor) delete group.color;
    if (position !== args.group) {
      item.groups.splice(args.group - 1,1);
      item.groups.splice(position - 1,0,group);
    }
    return {presets,result:{group:position,previousPosition:args.group,name:group.name,enabled:!group.off,color:group.color ?? null}};
  }
  if (operation === 'preset_group_delete') {
    item.groups.splice(args.group - 1,1);
    return {presets,result:{deletedGroup:args.group,name:group.name,trapCount:group.suffixes.length}};
  }
  if (operation === 'preset_trap_reorder') {
    const {prefix, position} = args;
    const from = group.suffixes.indexOf(prefix);
    if (from < 0) throw Error('Trap tidak ada di grup: ' + prefix);
    if (position > group.suffixes.length) throw Error('Nomor melebihi jumlah trap dalam grup.');
    if (from !== position - 1) {
      group.suffixes.splice(from, 1);
      group.suffixes.splice(position - 1, 0, prefix);
      if (group.pin) delete group.pin[prefix];
    }
    return {presets,result:{group:args.group,prefix,previousPosition:from + 1,position}};
  }
  const requested = [...new Set(args.prefixes)];
  if (operation === 'preset_traps_add') {
    if (args.mode === 'normal' && requested.some(prefix => prefix.length > 3)) throw Error('Mode Normal menerima maksimal 3 huruf.');
    const otherGroups = new Set(item.groups.filter(other => other !== group).flatMap(other => other.suffixes));
    const elsewhere = requested.filter(prefix => otherGroups.has(prefix));
    if (elsewhere.length) throw Error('Trap sudah berada di grup lain: ' + elsewhere.join(', '));
    const added = requested.filter(prefix => !group.suffixes.includes(prefix));
    group.suffixes.push(...added);
    return {presets,result:{group:args.group,added}};
  }
  const destination = findGroup(item,args.toGroup);
  if (destination === group) throw Error('Pilih grup tujuan yang berbeda.');
  const present = new Set(group.suffixes);
  const missing = requested.filter(prefix => !present.has(prefix));
  if (missing.length) throw Error('Trap tidak ada di grup asal: ' + missing.join(', '));
  removeMembers(group,new Set(requested),args.mode,item.id,args.group,[]);
  destination.suffixes.push(...requested.filter(prefix => !destination.suffixes.includes(prefix)));
  return {presets,result:{fromGroup:args.group,toGroup:args.toGroup,moved:requested}};
}

module.exports = { presetTools, validatePresetTool, editPresets };
