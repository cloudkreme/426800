'use strict';

const bulk = (pattern) => ({
  type: 'array', items: {type: 'string', pattern}, minItems: 1, maxItems: 1000
});

const commands = {
  words: {prefix: 'sk cek', size: 15},
  traps: {prefix: 'sk trap', size: 5}
};

const itemSchemas = {words:bulk('^[a-z]{2,128}$'),traps:bulk('^[a-z]{1,7}$')};
const botTools = [
  {
    name: 'bot_commands_prepare',
    description: 'Jalankan Salin untuk Bot pada daftar kata atau trap yang diberikan, termasuk hasil tool lain. Kembalikan perintah Discord siap salin dalam batch.',
    inputSchema: {
      type: 'object',
      properties: {
        kind: {type: 'string', enum: Object.keys(commands)},
        items: bulk('^[a-z]{1,128}$')
      },
      required: ['kind','items'], additionalProperties: false
    },
    annotations: {readOnlyHint:true,destructiveHint:false,openWorldHint:false}
  },
  {
    name: 'preset_traps_for_bot',
    description: 'Jalankan Salin ke Bot untuk trap dari preset akun. Pakai preset aktif bila presetId kosong. group adalah posisi 1-based dari presets_list.',
    inputSchema: {
      type: 'object',
      properties: {
        mode: {type:'string',enum:['normal','brutal','ranked']},
        presetId: {type:'string',minLength:1,maxLength:128},
        group: {type:'integer',minimum:1,maximum:10000}
      },
      required: ['mode'], additionalProperties:false
    },
    annotations: {readOnlyHint:true,destructiveHint:false,openWorldHint:false}
  }
];
function botCommands(kind, items) {
  const {prefix,size} = commands[kind];
  const unique = [...new Set(items)];
  const batches = [];
  for (let offset = 0; offset < unique.length; offset += size) {
    batches.push(prefix + ' ' + unique.slice(offset,offset+size).join(' '));
  }
  return {kind,total:unique.length,batchSize:size,commands:batches};
}

module.exports = {botTools, itemSchemas, botCommands};
