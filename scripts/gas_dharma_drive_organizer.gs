/**
 * Google Apps Script — Dharma_Finished_Videos Subfolder Uploader & Retroactive Organizer
 *
 * วิธีใช้งาน (Copy & Paste ลงในโปรเจกต์ Google Apps Script ของ DHARMA_GAS_URL):
 * 1. นำฟังก์ชัน `getOrCreateNestedFolder_`, `inferDriveSubfolderFromFilename_`,
 *    `handleUploadEpisodeVideo_`, `handleUploadEpisodeImage_` และ `organizeExistingVideosInDrive`
 *    ไปวางในโปรเจกต์ Apps Script เดิมของคุณ
 * 2. ในฟังก์ชัน `doPost(e)` เดิม ให้ส่งต่อ 2 action นี้:
 *      if (data.action === 'upload_episode_video') return _jsonOut(handleUploadEpisodeVideo_(data));
 *      if (data.action === 'upload_episode_image') return _jsonOut(handleUploadEpisodeImage_(data));
 * 3. กด Deploy -> Manage deployments -> Edit -> New version เพื่อให้ Web App อัปเดต
 * 4. หากต้องการจัดระเบียบไฟล์ .mp4 เก่าที่กองอยู่หน้าแรกของ Dharma_Finished_Videos:
 *    เลือกฟังก์ชัน `organizeExistingVideosInDrive` บนแถบด้านบนแล้วกด Run ครั้งเดียว
 */

var ROOT_FINISHED_FOLDER = 'Dharma_Finished_Videos';
var DEFAULT_CHANNEL_SUBFOLDER = '10_Dharma_Studio_รันมือ';

function doGet(e) {
  return _jsonOut({ ok: true, service: 'Mode 12 Standalone GAS', timestamp: new Date().toISOString() });
}

/**
 * Router ตัวอย่างสำหรับ Web App (ใช้ร่วมกับ doPost(e) เดิมได้เลย)
 */
function doPost(e) {
  try {
    var data = JSON.parse((e && e.postData && e.postData.contents) ? e.postData.contents : '{}');
    var action = String(data.action || '').trim();
    if (action === 'upload_episode_video') {
      return _jsonOut(handleUploadEpisodeVideo_(data));
    }
    if (action === 'upload_episode_image') {
      return _jsonOut(handleUploadEpisodeImage_(data));
    }
    if (action === 'upload_visual_bank_image') {
      return _jsonOut(handleUploadVisualBankImage_(data));
    }
    if (action === 'download_visual_bank_image') {
      return _jsonOut(handleDownloadVisualBankImage_(data));
    }
    if (action === 'list_visual_bank_images') {
      return _jsonOut(handleListVisualBankImages_(data));
    }
    if (action === 'list_videos') {
      return _jsonOut(handleListVideos_(data));
    }
    if (action === 'get_video') {
      return _jsonOut(handleGetVideo_(data));
    }
    if (action === 'mode12_story_queue_pop') {
      return _jsonOut(handleMode12QueuePop_(data));
    }
    if (action === 'mode12_story_queue_update') {
      return _jsonOut(handleMode12QueueUpdate_(data));
    }
    if (action === 'archive_drive_file') {
      return _jsonOut(handleArchiveDriveFile_(data));
    }
    return _jsonOut({ ok: false, error: 'unknown_action: ' + action });
  } catch (err) {
    return _jsonOut({ ok: false, error: String(err) });
  }
}

function handleArchiveDriveFile_(data) {
  var rootFolder = getRootFinishedFolder_();
  var subfolder = String(data.subfolder || '12_ละครยาว_25D').trim();
  var filename = String(data.filename || '').trim();
  if (!filename) return { ok: false, error: 'missing_filename' };
  var targetFolder = getOrCreateNestedFolder_(rootFolder, subfolder);
  var archivedCount = archiveOrReplaceExisting_(targetFolder, filename, 'archive_or_replace');
  return {
    ok: true,
    subfolder: subfolder,
    filename: filename,
    archived_count: archivedCount
  };
}

var ROOT_VISUAL_BANK_FOLDER = 'AFS_Visual_Bank';

function getRootVisualBankFolder_() {
  var it = DriveApp.getFoldersByName(ROOT_VISUAL_BANK_FOLDER);
  return it.hasNext() ? it.next() : DriveApp.createFolder(ROOT_VISUAL_BANK_FOLDER);
}

/**
 * แทนที่หรือย้ายไฟล์ชื่อซ้ำเข้าโฟลเดอร์ _Archive เพื่อไม่ให้กองทับกันในโฟลเดอร์ปลายทาง
 */
function archiveOrReplaceExisting_(targetFolder, filename, dedupePolicy) {
  var policy = String(dedupePolicy || 'archive_or_replace').trim().toLowerCase();
  var existing = targetFolder.getFilesByName(filename);
  var archivedCount = 0;
  var stamp = Utilities.formatDate(new Date(), 'UTC', 'yyyyMMdd_HHmmss');
  var archiveFolder = null;
  while (existing.hasNext()) {
    var oldFile = existing.next();
    if (policy === 'trash') {
      oldFile.setTrashed(true);
    } else {
      try {
        if (!archiveFolder) {
          archiveFolder = getOrCreateNestedFolder_(targetFolder, '_Archive');
        }
        oldFile.setName(stamp + '_' + oldFile.getName());
        if (typeof oldFile.moveTo === 'function') {
          oldFile.moveTo(archiveFolder);
        } else {
          archiveFolder.addFile(oldFile);
          targetFolder.removeFile(oldFile);
        }
      } catch (archErr) {
        oldFile.setTrashed(true);
      }
    }
    archivedCount++;
  }
  return archivedCount;
}

/**
 * Handler สำหรับ action === "upload_visual_bank_image"
 * เก็บภาพ QC >= 8/10 ลง AFS_Visual_Bank/<mode>/
 */
function handleUploadVisualBankImage_(data) {
  var rootBank = getRootVisualBankFolder_();
  var mode = String(data.mode || 'generic').trim();
  var filename = String(data.filename || ('bank_' + Date.now() + '.jpg')).trim();
  var mimeType = String(data.mime_type || 'image/jpeg').trim();
  var targetFolder = getOrCreateNestedFolder_(rootBank, mode);

  var bytes = Utilities.base64Decode(String(data.base64 || ''));
  var blob = Utilities.newBlob(bytes, mimeType, filename);

  if (data.replace_existing !== false) {
    archiveOrReplaceExisting_(targetFolder, filename, data.dedupe_policy || 'archive_or_replace');
  }
  var file = targetFolder.createFile(blob);
  return {
    ok: true,
    file_id: file.getId(),
    file_url: file.getUrl(),
    folder_url: targetFolder.getUrl(),
    subfolder: ROOT_VISUAL_BANK_FOLDER + '/' + mode
  };
}

function handleDownloadVisualBankImage_(data) {
  var fileId = String(data.file_id || '').trim();
  if (!fileId) return { ok: false, error: 'missing_file_id' };
  var f = DriveApp.getFileById(fileId);
  var mime = String(f.getMimeType() || '');
  if (mime === 'application/vnd.google-apps.document') {
    var docText = DocumentApp.openById(fileId).getBody().getText();
    return {
      ok: true,
      file_id: f.getId(),
      name: f.getName(),
      mime_type: 'text/plain',
      base64: Utilities.base64Encode(Utilities.newBlob(docText, 'text/plain', f.getName()).getBytes())
    };
  }
  var blob = f.getBlob();
  return {
    ok: true,
    file_id: f.getId(),
    name: f.getName(),
    mime_type: blob.getContentType(),
    base64: Utilities.base64Encode(blob.getBytes())
  };
}

function collectNonTrashedVisualBankFiles_(folder, relPrefix, out, depth) {
  if (depth > 4) return;
  if (typeof folder.isTrashed === 'function' && folder.isTrashed()) return;

  var files = folder.getFiles();
  while (files.hasNext()) {
    var f = files.next();
    if (typeof f.isTrashed === 'function' && f.isTrashed()) continue;
    var fname = String(f.getName() || '');
    out.push({
      id: f.getId(),
      name: fname,
      folder: relPrefix,
      rel_path: relPrefix ? (relPrefix + '/' + fname) : fname,
      size: f.getSize(),
      mime_type: f.getMimeType(),
      updated_at: f.getLastUpdated() ? f.getLastUpdated().toISOString() : ''
    });
  }

  var subFolders = folder.getFolders();
  while (subFolders.hasNext()) {
    var sf = subFolders.next();
    if (typeof sf.isTrashed === 'function' && sf.isTrashed()) continue;
    var sname = String(sf.getName() || '').trim();
    if (!sname || sname === '_Archive') continue;
    var nextPrefix = relPrefix ? (relPrefix + '/' + sname) : sname;
    collectNonTrashedVisualBankFiles_(sf, nextPrefix, out, depth + 1);
  }
}

function handleListVisualBankImages_(data) {
  var rootBank = getRootVisualBankFolder_();
  var mode = String(data.mode || '').trim();
  var folder = mode ? getOrCreateNestedFolder_(rootBank, mode) : rootBank;
  var out = [];
  collectNonTrashedVisualBankFiles_(folder, mode, out, 0);
  return { ok: true, mode: mode, files: out };
}

/**
 * Handler สำหรับ action === "list_videos" (ใช้โดย Mode 92 Auto Compilation)
 */
function handleListVideos_(data) {
  var rootFolder = getRootFinishedFolder_();
  var subfolder = String(data.subfolder || '').trim();
  var folder = subfolder ? getOrCreateNestedFolder_(rootFolder, subfolder) : rootFolder;
  var files = folder.getFiles();
  var out = [];
  while (files.hasNext()) {
    var f = files.next();
    var name = String(f.getName() || '');
    if (!/\.mp4$/i.test(name)) continue;
    if (/_SHORT\.mp4$|_tgcomp\.mp4$/i.test(name)) continue;
    out.push({
      id: f.getId(),
      name: name,
      size: f.getSize(),
      updated_at: f.getLastUpdated() ? f.getLastUpdated().toISOString() : ''
    });
  }
  out.sort(function(a, b) {
    return String(a.updated_at).localeCompare(String(b.updated_at));
  });
  return { ok: true, subfolder: subfolder, files: out };
}

/**
 * Handler สำหรับ action === "get_video" (ส่งเนื้อไฟล์ MP4 แบบ base64 ให้ Mode 92)
 */
function handleGetVideo_(data) {
  var fileId = String(data.file_id || '').trim();
  if (!fileId) return { ok: false, error: 'missing_file_id' };
  var f = DriveApp.getFileById(fileId);
  var bytes = f.getBlob().getBytes();
  return {
    ok: true,
    file_id: f.getId(),
    name: f.getName(),
    base64: Utilities.base64Encode(bytes)
  };
}

/**
 * สร้างหรือดึงโฟลเดอร์ซ้อนหลายชั้นใต้ rootFolder (รองรับ path เช่น "02_พระไตรปิฎก_SuttaCentral/Drafts")
 */
function getOrCreateNestedFolder_(rootFolder, pathStr) {
  var current = rootFolder;
  var raw = String(pathStr || '').trim();
  if (!raw) return current;

  var parts = raw.split('/');
  for (var i = 0; i < parts.length; i++) {
    var seg = String(parts[i] || '').trim();
    if (!seg || seg === '.' || seg === '..') continue;
    var it = current.getFoldersByName(seg);
    current = it.hasNext() ? it.next() : current.createFolder(seg);
  }
  return current;
}

/**
 * ดึงหรือสร้างโฟลเดอร์หลัก Dharma_Finished_Videos
 */
function getRootFinishedFolder_() {
  var it = DriveApp.getFoldersByName(ROOT_FINISHED_FOLDER);
  return it.hasNext() ? it.next() : DriveApp.createFolder(ROOT_FINISHED_FOLDER);
}

/**
 * Handler สำหรับ action === "upload_episode_video"
 * บันทึกไฟล์ MP4 ลงใน Dharma_Finished_Videos/<data.subfolder>/ (รองรับโฟลเดอร์ซ้อน /Drafts)
 */
function handleUploadEpisodeVideo_(data) {
  var rootFolder = getRootFinishedFolder_();
  var filename = String(data.filename || ((data.episode_code || 'episode') + '.mp4')).trim();
  var subfolder = String(data.subfolder || '').trim();
  if (!subfolder) {
    subfolder = inferDriveSubfolderFromFilename_(filename, data.story_mode || '');
  }
  var targetFolder = getOrCreateNestedFolder_(rootFolder, subfolder);

  var bytes = Utilities.base64Decode(String(data.base64 || ''));
  var blob = Utilities.newBlob(bytes, 'video/mp4', filename);

  // ย้ายเวอร์ชันเก่าเข้า _Archive หรือแทนที่ไฟล์ชื่อเดิมไม่ให้กองซ้ำ
  var archivedCount = archiveOrReplaceExisting_(targetFolder, filename, data.dedupe_policy || 'archive_or_replace');

  var file = targetFolder.createFile(blob);
  try {
    file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
  } catch (shareErr) {
    Logger.log('setSharing skipped: ' + shareErr);
  }

  return {
    ok: true,
    file_id: file.getId(),
    file_url: file.getUrl(),
    folder_url: targetFolder.getUrl(),
    subfolder: subfolder,
    archived_duplicates: archivedCount
  };
}

/**
 * Handler สำหรับ action === "upload_episode_image"
 * บันทึกภาพประกอบลงใน Dharma_Finished_Videos/<data.subfolder>/<episode_code>_images/
 */
function handleUploadEpisodeImage_(data) {
  var rootFolder = getRootFinishedFolder_();
  var episodeCode = String(data.episode_code || '').trim();
  var filename = String(data.filename || 'scene.jpg').trim();
  var mimeType = String(data.mime_type || 'image/jpeg').trim();
  var subfolder = String(data.subfolder || '').trim();
  if (!subfolder) {
    subfolder = inferDriveSubfolderFromFilename_(episodeCode || filename, data.story_mode || '');
  }
  var fullSubPath = episodeCode ? (subfolder + '/' + episodeCode + '_images') : subfolder;
  var targetFolder = getOrCreateNestedFolder_(rootFolder, fullSubPath);

  var bytes = Utilities.base64Decode(String(data.base64 || ''));
  var blob = Utilities.newBlob(bytes, mimeType, filename);

  var archivedCount = archiveOrReplaceExisting_(targetFolder, filename, data.dedupe_policy || 'archive_or_replace');

  var file = targetFolder.createFile(blob);
  return {
    ok: true,
    file_id: file.getId(),
    file_url: file.getUrl(),
    folder_url: targetFolder.getUrl(),
    subfolder: fullSubPath,
    archived_duplicates: archivedCount
  };
}

/**
 * วิเคราะห์โฟลเดอร์ปลายทาง (01_–92_ และ /Drafts) จากชื่อไฟล์หรือ story_mode
 */
function inferDriveSubfolderFromFilename_(filename, storyMode) {
  var nameUp = String(filename || '').trim().toUpperCase();
  var modeUp = String(storyMode || '').trim().toUpperCase();
  var baseFolder = DEFAULT_CHANNEL_SUBFOLDER;

  var modeMap = {
    'AUDIOBOOK': '01_ลูกถามแม่ตอบ_หนังสือเสียง',
    'DUAL_MOM_SON': '01_ลูกถามแม่ตอบ_หนังสือเสียง',
    'BOOK_FILE': '01_ลูกถามแม่ตอบ_หนังสือเสียง',
    'TRIPITAKA_SERIES': '02_พระไตรปิฎก_SuttaCentral',
    'GROUNDED_STORYTELLING': '02_พระไตรปิฎก_SuttaCentral',
    'SUTTACENTRAL': '02_พระไตรปิฎก_SuttaCentral',
    'SUTTACENTRAL_VERBATIM': '02_พระไตรปิฎก_SuttaCentral',
    'HISTORY_LONGFORM': '03_ประวัติศาสตร์ยาว_YouTube',
    'PROMPT_HISTORY': '03_ประวัติศาสตร์ยาว_YouTube',
    'ENGLISH_DIALOGUE_AB': '04_บทสนทนาอังกฤษ_AB',
    'DUAL_EN_AB': '04_บทสนทนาอังกฤษ_AB',
    'PSYCH_COMEDY_2D': '05_จิตวิทยาเรื่องรอบตัว_2D',
    'PSYCH_COMEDY': '05_จิตวิทยาเรื่องรอบตัว_2D',
    'DHARMA_FRIENDS_2D': '06_ธรรมะ2D_เณรน้อย_พี่ธรรม',
    'WALK_TON_FRIEND': '06_ธรรมะ2D_เณรน้อย_พี่ธรรม',
    'COMIC_TON_FRIEND': '06_ธรรมะ2D_เณรน้อย_พี่ธรรม',
    'WALK_NEN_DHARMA': '06_ธรรมะ2D_เณรน้อย_พี่ธรรม',
    'NEN_DHARMA_WALK': '06_ธรรมะ2D_เณรน้อย_พี่ธรรม',
    'SHADIAN_ASSET_DIRECTOR': '07_นิทาน2D_Shadian',
    'SHADIAN_2D': '07_นิทาน2D_Shadian',
    'ARCADE_ASMR': '08_เกมฟิสิกส์_ASMR',
    'PHYSICS_ASMR': '08_เกมฟิสิกส์_ASMR',
    'AUTO_ANIME': '09_อนิเมะเรื่องยาว_ตำนานลึกลับ',
    'ANIME': '09_อนิเมะเรื่องยาว_ตำนานลึกลับ',
    'ANIME_MYSTERY_LEGEND': '09_อนิเมะเรื่องยาว_ตำนานลึกลับ',
    'DHARMA_60S_PURE': '10_Dharma_Studio_รันมือ',
    'CLASSIC_STORY_PREMIUM': '10_Dharma_Studio_รันมือ',
    'HOOK_TRIPITAKA': '10_Dharma_Studio_รันมือ',
    'SURREAL_DHARMA_ART': '10_Dharma_Studio_รันมือ',
    'TON_FREESTYLE_TALK': '10_Dharma_Studio_รันมือ',
    'THAI_MV_2D': '11_MVเพลงไทย_2D',
    'THAI_MV_SHORTS': '11_MVเพลงไทย_2D',
    'MV11': '11_MVเพลงไทย_2D',
    '12': '12_ละครยาว_25D',
    'MODE12': '12_ละครยาว_25D',
    'CUTOUT_LONGFORM_DRAMA': '12_ละครยาว_25D',
    'AUTO_COMPILATION': '92_รวมคลิปรายสัปดาห์'
  };

  if (modeUp && modeMap[modeUp]) {
    baseFolder = modeMap[modeUp];
  } else if (nameUp.indexOf('BOOK') === 0) {
    baseFolder = '01_ลูกถามแม่ตอบ_หนังสือเสียง';
  } else if (nameUp.indexOf('TIPITAKA') === 0 || nameUp.indexOf('SUTTA') === 0) {
    baseFolder = '02_พระไตรปิฎก_SuttaCentral';
  } else if (nameUp.indexOf('HIST') === 0) {
    baseFolder = '03_ประวัติศาสตร์ยาว_YouTube';
  } else if (nameUp.indexOf('ENAB') === 0) {
    baseFolder = '04_บทสนทนาอังกฤษ_AB';
  } else if (nameUp.indexOf('PSYCH') === 0) {
    baseFolder = '05_จิตวิทยาเรื่องรอบตัว_2D';
  } else if (
    nameUp.indexOf('WALK_') === 0 ||
    nameUp.indexOf('COMIC_') === 0 ||
    nameUp.indexOf('NEN_') === 0 ||
    nameUp.indexOf('DHARMA_FRIENDS') === 0
  ) {
    baseFolder = '06_ธรรมะ2D_เณรน้อย_พี่ธรรม';
  } else if (nameUp.indexOf('SHADIAN') === 0) {
    baseFolder = '07_นิทาน2D_Shadian';
  } else if (
    nameUp.indexOf('ARCADE') === 0 ||
    nameUp.indexOf('PHYSICS') === 0 ||
    nameUp.indexOf('MATH_') === 0 ||
    nameUp.indexOf('COOKING') === 0
  ) {
    baseFolder = '08_เกมฟิสิกส์_ASMR';
  } else if (nameUp.indexOf('MV11') === 0 || nameUp.indexOf('THAI_MV') === 0) {
    baseFolder = '11_MVเพลงไทย_2D';
  } else if (nameUp.indexOf('MODE12') === 0 || nameUp.indexOf('CUTOUT_') === 0) {
    baseFolder = '12_ละครยาว_25D';
  } else if (nameUp.indexOf('COMPILATION') === 0) {
    baseFolder = '92_รวมคลิปรายสัปดาห์';
  } else if (
    nameUp.indexOf('PURE-') === 0 ||
    nameUp.indexOf('EP01_YEAR') === 0 ||
    nameUp.indexOf('RND-') === 0 ||
    nameUp.indexOf('DHARMA_') === 0
  ) {
    baseFolder = '10_Dharma_Studio_รันมือ';
  } else if (nameUp.indexOf('ANIME') === 0 || nameUp.indexOf('EP') === 0) {
    baseFolder = '09_อนิเมะเรื่องยาว_ตำนานลึกลับ';
  }

  if (nameUp.indexOf('_DRAFT') >= 0) {
    return baseFolder + '/Drafts';
  }
  return baseFolder;
}

/**
 * ฟังก์ชันกดรันครั้งเดียวเพื่อจัดระเบียบไฟล์ .mp4 เก่าที่วางอยู่หน้าแรกของ Dharma_Finished_Videos
 * ย้ายเข้าโฟลเดอร์ย่อย 01_–92_ (และ /Drafts ถ้าชื่อไฟล์มี _DRAFT) อัตโนมัติ
 */
function organizeExistingVideosInDrive() {
  var rootFolder = getRootFinishedFolder_();
  var files = rootFolder.getFiles();
  var movedCount = 0;
  var skippedCount = 0;
  var summary = {};

  while (files.hasNext()) {
    var file = files.next();
    var name = String(file.getName() || '');
    if (!/\.mp4$/i.test(name)) {
      skippedCount++;
      continue;
    }

    var targetPath = inferDriveSubfolderFromFilename_(name, '');
    var targetFolder = getOrCreateNestedFolder_(rootFolder, targetPath);

    if (typeof file.moveTo === 'function') {
      file.moveTo(targetFolder);
    } else {
      targetFolder.addFile(file);
      rootFolder.removeFile(file);
    }

    movedCount++;
    summary[targetPath] = (summary[targetPath] || 0) + 1;
    Logger.log('Moved: ' + name + ' -> ' + ROOT_FINISHED_FOLDER + '/' + targetPath);
  }

  Logger.log('=== Organize Complete ===');
  Logger.log('Moved MP4s: ' + movedCount + ' | Skipped non-MP4s: ' + skippedCount);
  Logger.log('Breakdown: ' + JSON.stringify(summary));
  return { ok: true, moved: movedCount, skipped: skippedCount, breakdown: summary };
}

function handleMode12QueuePop_(data) {
  var sheetId = String(data.spreadsheet_id || '').trim();
  if (!sheetId) return { ok: false, error: 'missing_spreadsheet_id' };
  var tabName = String(data.sheet_name || 'Story_Queue').trim();
  var targetEp = String(data.episode_id || '').trim().toUpperCase();
  var ss = SpreadsheetApp.openById(sheetId);
  var sheet = ss.getSheetByName(tabName) || ss.getSheets()[0];
  var values = sheet.getDataRange().getValues();
  if (!values || values.length < 2) return { ok: false, error: 'empty_queue' };
  var headers = values[0].map(function(h) { return String(h || '').trim(); });
  var epIdx = headers.indexOf('EP_ID');
  var statusIdx = headers.indexOf('Status');
  var linkIdx = headers.indexOf('Script_Link');
  if (statusIdx < 0) return { ok: false, error: 'missing_status_column' };
  for (var r = 1; r < values.length; r++) {
    if (targetEp) {
      var epVal = epIdx >= 0 ? String(values[r][epIdx] || '').trim().toUpperCase() : '';
      if (epVal !== targetEp) continue;
    } else {
      var st = String(values[r][statusIdx] || '').trim().toUpperCase();
      if (st !== 'SCRIPT_READY') continue;
    }
    var rowObj = { row_index: r + 1 };
    for (var c = 0; c < headers.length; c++) {
      if (headers[c]) rowObj[headers[c]] = values[r][c];
    }
    var link = linkIdx >= 0 ? String(values[r][linkIdx] || '').trim() : '';
    var m = link.match(/\/d\/([a-zA-Z0-9_-]{15,})/);
    var docId = m ? m[1] : '';
    var scriptMd = '';
    if (docId) {
      try {
        scriptMd = DocumentApp.openById(docId).getBody().getText();
      } catch (docErr) {
        scriptMd = DriveApp.getFileById(docId).getBlob().getDataAsString('UTF-8');
      }
    }
    return { ok: true, row: rowObj, script_md: scriptMd };
  }
  return { ok: false, error: targetEp ? ('episode_not_found:' + targetEp) : 'no_script_ready_rows' };
}

function handleMode12QueueUpdate_(data) {
  var sheetId = String(data.spreadsheet_id || '').trim();
  if (!sheetId) return { ok: false, error: 'missing_spreadsheet_id' };
  var tabName = String(data.sheet_name || 'Story_Queue').trim();
  var targetEp = String(data.ep_id || '').trim();
  var newStatus = String(data.status || 'RENDERED').trim();
  var ss = SpreadsheetApp.openById(sheetId);
  var sheet = ss.getSheetByName(tabName) || ss.getSheets()[0];
  var values = sheet.getDataRange().getValues();
  if (!values || values.length < 2) return { ok: false, error: 'empty_queue' };
  var headers = values[0].map(function(h) { return String(h || '').trim(); });
  var epIdx = headers.indexOf('EP_ID');
  var statusIdx = headers.indexOf('Status');
  if (statusIdx < 0) return { ok: false, error: 'missing_status_column' };
  var rowNum = Number(data.row_index || 0);
  if (epIdx >= 0 && targetEp) {
    for (var r = 1; r < values.length; r++) {
      if (String(values[r][epIdx] || '').trim() === targetEp) {
        rowNum = r + 1;
        break;
      }
    }
  }
  if (rowNum < 2 || rowNum > values.length) return { ok: false, error: 'row_not_found' };
  sheet.getRange(rowNum, statusIdx + 1).setValue(newStatus);
  return { ok: true, ep_id: targetEp, row_index: rowNum, status: newStatus };
}

function _jsonOut(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
