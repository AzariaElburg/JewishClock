#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// The clock's own words that tests look for - defined ONCE, here (the user,
// 2026-11-20). The clock's code uses them by name; the clock serves the same list
// at GET /api/texts (jcsim, jcclock: --texts), so a test asks "what does the clock
// say in this situation?" and gets exactly what the code uses - never a copy that
// can drift. A test asking for a name not listed fails, saying so
// (sim/clock_facts.py ClockWords). sim/scrambled_build.py proves it: every text
// scrambled, the tests still pass.
// Three groups, one namespace (a name used twice doesn't compile):
//   SCREEN - what the screen shows (system messages: English in every display language);
//   ANSWER - what the clock answers the page / a request (refusals, problems, states);
//   LOG    - log lines tests read (printf formats: %d, %s... - used with
//            DiagnosticLog::record() / CLOCK_LOGF(), never CLOCK_LOG: that one glues
//            a written-out format at compile time).
// {} = what the clock fills in, in order (fill()).
// A new text a test needs: a line here, used through Texts::.
// ─────────────────────────────────────────────────────────────────────────────
#include <Arduino.h>
#include <ArduinoJson.h>
#include <initializer_list>

#define SCREEN_TEXTS(X) \
    X(screenNoInternet,       "No internet!") \
    X(screenNoTimeServerForDays,            "No NTP for {} days") \
    X(screenUpdateToVersionFailed,     "Update to {} failed") \
    X(screenErrorSeeSettings, "Error - see Settings") \
    X(screenTimeServerRefusedSeeSettings, "NTP server refused - see Settings") \
    X(screenClocksOwnWifiNameAndPassword,        "Clock's Wi-Fi: {} - password {}") \
    X(screenSeparatorBetweenParts,        " - ") \
    X(screenWaitingForTime,   "Waiting for the time...") \
    X(screenConnectingToNetwork,       "Connecting to {}...") \
    X(screenLookingForWifi,   "Looking for Wi-Fi...") \
    X(screenNoWifiConfiguredStartingOwnWifi, "No Wi-Fi configured. Starting AP...") \
    X(screenSetupJoinWifiAndOpenAddress,        "Setup: join Wi-Fi {} - password {} - open 192.168.4.1") \
    X(screenUpdating,         "Updating...") \
    X(screenAccessCode, "Code: {}") \
    X(screenLoading,          "Loading...") \
    X(screenEndOfDemo, "End of demo") \
    X(screenHebrewLetterSuffixAfterDayNumber, " \xD7\x94\xD7\xB3")

#define ANSWER_TEXTS(X) \
    X(answerTimeServerReplyWrongMode, "not a server's reply (mode {})") \
    X(answerTimeServerReplyNotAnswerToQuestion,      "not an answer to the clock's question (late, repeated or forged)") \
    X(answerTimeServerClockUnsetStratum,     "the server's own clock isn't set (stratum {})") \
    X(answerTimeServerClockUnsetAlarm,     "the server's own clock isn't set (alarm)") \
    X(answerTimeServerImpossibleTravelTime, "impossible travel time ({} ms)") \
    X(answerTimeServerKissOfDeath,           "kiss-o'-death {}") \
    X(answerUpdateFailedWithReason,         "Update FAILED - {}.") \
    X(answerUpdateFeedAsksToWaitTryAgainInMinutes, "The update service asked the clock to wait - try again in {} min.") \
    X(answerServiceAsksToWaitTryAgainInMinutes, "the service asked the clock to wait - try again in {} min") \
    X(answerUpdateRefusedNotSigned,      "the update file is not signed - only updates signed by the clock's maker are installed") \
    X(answerUpdateRefusedNoUpdateKey,          "the clock has no update key, so it can't check this file - paste the key first (Settings > Clock software > Update key)") \
    X(answerUpdateRefusedSignatureMismatch,   "the update file's signature does not match - it was changed, or is not from the clock's maker") \
    X(answerUpdateRefusedNoRoomForFiles,         "not enough room on the clock for this update's changed files - removing some event pictures makes room") \
    X(answerUpdateRefusedDamagedFile,    "damaged file in the update ({}) - please download it again") \
    X(answerUpdateRefusedFileMayNotBeReplaced,  "the update contains a file it may not replace: {}") \
    X(answerUpdateRefusedFirmwareInvalid, "the firmware in the update is not valid") \
    X(answerUpdateFirmwareCouldNotStart, "the firmware could not be started ({})") \
    X(answerUpdateRefusedUnknownEntryKind,   "unknown kind of entry in the update file") \
    X(answerUpdateFirmwareWriteFailed,    "writing the firmware failed ({})") \
    X(answerUpdateRefusedNotAClockUpdateFile,    "this is not a clock update file") \
    X(answerUpdateRefusedFileDamaged,        "the update file is damaged") \
    X(answerUpdateRefusedOlderVersion,   "this is an older version ({}) than the clock's ({}) - it can't read this version's settings and events; install it only with \"erase everything\" (then restore them from an Excel export)") \
    X(answerUpdateRefusedCannotReadDataInstallIntermediateFirst,   "version {} can't read this clock's data directly - install a version {}.x first") \
    X(answerUpdateRefusedFileEmpty,          "the update file is empty") \
    X(answerUpdateRefusedFileIncomplete,     "the update file is incomplete - please download it again") \
    X(answerUpdateUploadStalled,        "the upload stopped before it was complete - please try again") \
    X(answerUpdateRefusedPlainFirmwareUnsigned,  "a plain firmware file has no signature - only update packages (.jcupdate) are installed") \
    X(answerUpdateRefusedNoFirmwareInFile,     "the update file has no firmware in it") \
    X(answerUpdateFirmwareCouldNotBeInstalled,   "the firmware in the update could not be installed ({})") \
    X(answerUpdateNothingUploaded,        "nothing was uploaded") \
    X(answerUpdateRefusedAnotherInProgress,           "another update is being received right now - try again when it is done") \
    X(answerUpdateOkInstallingRebooting,     "Update OK. Installing version {}. Rebooting...") \
    X(answerClockInitializing,      "{} is initializing...") \
    X(answerClockSynchronizingTimeAndCalendarWait,  "Synchronizing time and calendar data. Please wait.") \
    X(answerSetupSettingsSaved,        "Settings Saved") \
    X(answerSetupNotSaved,     "Not saved") \
    X(answerSetupPageBackLink, "Back") \
    X(answerSetupConnectingToNetwork, "Connecting to {}...") \
    X(answerSetupHotspotClosingSoon, "The setup hotspot will close shortly.") \
    X(answerSetupRedirectToClockInSeconds, "If your device supports mDNS, you will be redirected to {} in {} seconds.") \
    X(answerSetupOtherwiseCheckRouterForAddress, "Otherwise, check your router for the new IP address.") \
    X(answerSetupNetworkNameNeeded,     "Please enter the network's name.") \
    X(answerSetupNetworkNameTooLong,  "The network name is too long: {}, the most Wi-Fi allows.") \
    X(answerSetupPasswordTooLong,  "The password is too long: {}, the most Wi-Fi allows.") \
    X(answerSavedClockRestartsWithNewName,   "Saved - the clock restarts with its new name") \
    X(answerInvalidJson,       "Invalid JSON") \
    X(answerInvalidJsonArray,  "Invalid JSON array") \
    X(answerUnknownProblem,    "Unknown problem") \
    X(answerEventNeedsName,          "Please enter a name - who is this event for?") \
    X(answerDebugTimeChooseDateBetweenYears,        "Choose a date between the years {} and {}") \
    X(answerNotADateAndTime,       "Not a date and time: {}") \
    X(answerDebugTimeExpectedOffsetLocalOrTimestamp, "Expected offset, local or timestamp") \
    X(answerEventNotFound,     "Event not found") \
    X(answerEventNotInRecycleBin,          "Not in the recycle bin") \
    X(answerEventsNotSavedClockBeingReset,   "Not saved: the clock is being reset") \
    X(answerClockRestartingWithoutThisChange, "the clock is restarting without this change") \
    X(answerNoSuchPicture,     "No such picture") \
    X(answerReplacedIconsTooBig,       "Too big: replaced icons may use {} KB together, {} KB are left - a shorter animation fits") \
    X(answerAtLeastOneTimeServerNeeded,        "at least one time server is needed") \
    X(answerClocksOwnWifiPasswordNotChanged,    "Not changed - the password needs {}.") \
    X(answerOnlyPlainEnglishCharactersAllowed,         "only English letters, digits and plain signs (no Hebrew, no accents)") \
    X(answerClocksOwnWifiPasswordSameAsCurrent,          "That is the password it has.") \
    X(answerWifiNetworkFieldOnlyPlainCharacters,      "{}: only English letters, digits and plain signs (no Hebrew, no accents) - what every router takes") \
    X(answerAtLeastCharacters,      "at least {} characters") \
    X(answerAtMostCharacters,       "at most {} characters") \
    X(answerAtMostCharactersAndHebrewCount,    "at most {} characters ({} in Hebrew)") \
    X(answerAtMostLettersAndDigits,     "at most {} letters and digits") \
    X(answerFieldTooLong,           "{} is too long: {}.") \
    X(answerClockUsesNameMeanwhile,     " The clock uses \"{}\" meanwhile.") \
    X(answerLabelClockName,    "Clock name") \
    X(answerLabelNetworkName,      "Network {} name") \
    X(answerLabelNetworkPassword,  "Network {} password") \
    X(answerLabelSeparator,    "Separator") \
    X(answerLabelSetupNetworkName, "The network name") \
    X(answerLabelSetupPassword, "The password") \
    X(answerLabelEventNumbered,        "Event {}") \
    X(answerLabelEvent,   "Event") \
    X(answerLabelEventName,    "{} name") \
    X(answerOnlineUpdateFeedHasNoVersionsYet,      "No versions on the update feed yet") \
    X(answerOnlineUpdateFeedHasNoVersionsYetShort, "No versions on the feed yet") \
    X(answerOnlineUpdateFeedMissing,     "The update feed is not there ({})") \
    X(answerOnlineUpdateCouldNotAskForUpdates,     "Could not ask for updates ({})") \
    X(answerOnlineUpdateFeedAnswerCode,      "answer {}") \
    X(answerOnlineUpdateNoConnection,    "no connection") \
    X(answerOnlineUpdateFeedAnswerNotReadable,     "The update feed's answer is not readable") \
    X(answerOnlineUpdateFeedAnswerNoMemory,        "The clock's memory was too full to read the update feed's answer") \
    X(answerOnlineUpdateReleaseIsDraft,           "a draft") \
    X(answerOnlineUpdatePackageStillBeingUploaded,      "its package still being put up") \
    X(answerOnlineUpdatePackageUnknownSize,     "its package of unknown size") \
    X(answerOnlineUpdateVersionAvailable,       "Version {} is available") \
    X(answerOnlineUpdateLastTryFailedSuffix,   " - the last try ({}) failed: {}") \
    X(answerOnlineUpdateInstallFailedProblem,  "The update to {} from the internet did not install: {}") \
    X(answerOnlineUpdateFeedNotThereProblem,   "The update feed is not there - the clock can get no updates from the internet. Tell whoever maintains the clock. ({})") \
    X(answerCalendarOutOfDateProblem,   "The calendar (holidays, parasha, prayer times) has not been updated since {} and runs out on {} - {}. If this lasts, tell whoever maintains the clock.") \
    X(answerLocationLookupConnectionChanged, "the Wi-Fi connection changed while the place was being looked up - asked again") \
    X(answerLightSensorNotFound,        "The light sensor is not answering, so the brightness stays at the fixed level. Automatic brightness comes back by itself once the sensor answers.") \
    X(answerLightSensorNotAnswering,    "The light sensor stopped answering, so the brightness stays at the fixed level. Automatic brightness comes back by itself once it answers again.") \
    X(answerLightSensorStuck,           "The light sensor has read exactly {} lux for over {} minutes - it looks stuck, so the brightness stays at the fixed level. Automatic brightness comes back by itself once the reading changes.") \
    X(answerCalendarNoneProblem,        "The clock has had no calendar (holidays, parasha, prayer times) since it started - {}. If this lasts, tell whoever maintains the clock.") \
    X(answerCalendarCauseNoWifi,        "the clock is not connected to a Wi-Fi network") \
    X(answerCalendarCauseNoInternet,    "the internet is unreachable (the Wi-Fi network works)") \
    X(answerCalendarCauseHebcal, "the online Hebrew calendar service is not answering - the internet works") \
    X(answerCalendarCauseNameService, "the internet's name service (DNS) is not answering - the internet itself works") \
    X(answerCalendarCauseNoMemory,    "the clock's memory was too full to read the calendar's answer") \
    X(answerOnlineUpdateVersionNotReadyYet,        "Version {} is not ready yet ({})") \
    X(answerOnlineUpdateUpToDate,        "Up to date (newest: {})") \
    X(answerOnlineUpdateBeingInstalledFromPage,  "An update is being installed from the page") \
    X(answerOnlineUpdateDownloadingVersion,     "Downloading version {}") \
    X(answerOnlineUpdateDownloadFailed,  "The download failed ({})") \
    X(answerOnlineUpdateDownloadWrongSize,       "the download brought {} bytes, the feed names {}") \
    X(answerOnlineUpdateDownloadBrokeOff,        "The download broke off") \
    X(answerOnlineUpdateVersionInstalledRestarting,       "Version {} installed - restarting") \
    X(answerNotSavedStorageFull,       "Not saved: the clock's storage is full") \
    X(answerSavedButExtraMemoryLow,     "Saved, but only {}% of PSRAM remains free.") \
    X(answerEventNotSavedExtraMemoryLow, "Not saved: only {}% of PSRAM free (refusing new events below {}%).") \
    X(answerImportRefusedExtraMemoryLow, "Not imported: only {}% of PSRAM free (refusing below {}%).") \
    X(answerNotSavedExtraMemoryRanOut,       "Not saved: the clock ran out of PSRAM - nothing changed.") \
    X(answerEventsTooManyForClock,     "the clock holds at most {} events - this list has {}") \
    X(answerEventsFileTooManyKeptFirst, "The events file has {} events - the clock holds at most {}; the first {} were kept") \
    X(answerTimeServerNameInvalid,  "\"{}\" is not a time server name (letters, digits, dots and dashes, up to {})") \
    X(answerRestoredEventListFull,    "Restored {} - the event list is full") \
    X(answerRestoredEventCount,     "Restored {} events") \
    X(answerRestored,          "Restored") \
    X(answerNotSavedBecause,          "Not saved: {}") \
    X(answerSaveCouldNotStartNewCopy,      "the clock could not start a new copy of {} ({} KB free)") \
    X(answerSaveOnlyPartReachedStorage,         "only {} of {} bytes of {} reached the clock's storage ({} KB free)") \
    X(answerSaveCameOutEmpty,         "{} came out empty when put together for saving") \
    X(answerReadCouldNotOpenFile,        "{} could not be opened") \
    X(answerReadNoMemoryForWholeFile,    "not enough memory to read {} ({} bytes)") \
    X(answerReadOnlyPartOfFile,          "only {} of {} bytes of {} could be read") \
    X(answerRanOutOfMemoryPuttingAnswerTogether, "The clock ran out of memory putting this answer together - please try again.") \
    X(answerSaveRanOutOfMemoryPuttingTogether, "the clock ran out of memory putting {} together - part of it would be missing") \
    X(answerSaveCouldNotReplaceOldCopy,   "the clock could not put the new copy of {} in place of the old one") \
    X(answerSaveBlockedFileUnreadable,       "{} could not be read and could not be moved aside, so it is not written over") \
    X(answerNotSavedYetClockKeepsTrying,         "Not saved yet: {}. The clock keeps trying; Settings shows it until it works.") \
    X(answerSettingsSaveProblemKeepsTrying,    "The clock's settings could not be saved: {}. It keeps trying - until it works, a restart loses the latest changes.") \
    X(answerTimeNotKnownThen,                  "before the clock knew the time") \
    X(answerSettingsLostAtRestart,            "The clock restarted before it could save its latest settings (not saved since {}: {}). Those changes were lost - please check the settings.") \
    X(answerFileUnreadableAtStartKeptAside, "{} could not be read when the clock started, so the clock goes on without it. The file is kept on the clock as {} - restoring from an Excel export (or a backup) brings the contents back.") \
    X(answerTimeServerTestNoAddress,  "no such server (its name has no address)") \
    X(answerTimeServerTestNoPortOpened,     "the clock could not open a port for it") \
    X(answerTimeServerTestBadAnswer,  "it answered, but {}") \
    X(answerTimeServerTestNoAnswer,   "no answer from {}") \
    X(answerDateMismatchGregorianVersusHebrew,     "Date mismatch: {} is {}, but the Hebrew date says {}.") \
    X(answerDateMismatchHebrewVersusGregorian,     "Date mismatch: {} is {} (after sunset: the evening before), but the Gregorian date says {}.") \
    X(answerDateMismatchNeverSameDay,     "Date mismatch: {} and {} never fall on the same day, in any year.") \
    X(answerAfterSunsetSuffix,       " after sunset") \
    X(answerImportRefusedEventsHaveNoName,      "Not imported: event(s) {} have no name. Nothing was changed.") \
    X(answerNotAnUpdateKey,      "Not an update key") \
    X(answerClockNameCouldNotCheck,          "Not saved: the clock could not listen for other Wi-Fi networks just now, to make sure no other has this name - try again in a minute") \
    X(answerClockNameCheckingAvailable,      "Making sure this name is available...") \
    X(answerClockNameNeedsEnglishLetterOrDigit, "{} needs at least one English letter or digit - the clock's own Wi-Fi is named after it.") \
    X(answerClockNameTakenNotSaved,         "Not saved: another Wi-Fi network nearby is already called \"{}\" - perhaps another clock. Choose another name.") \
    X(answerClockNameSharedWithNearbyNetwork,          "Another Wi-Fi network nearby is also called \"{}\" - perhaps another clock with the same name. Give this clock another name (Settings > Wi-Fi > Clock name).") \
    X(answerEmailNotAnAddress,    "\"{}\" is not an email address.") \
    X(answerEmailAddressTooLong,   "An email address has at most {} characters.") \
    X(answerEmailServiceBusy,          "Still waiting for the mail service - try again in a moment.") \
    X(answerEmailClockOffline,       "The clock is not on the internet - try again later.") \
    X(answerEmailCodeSent,      "We sent a code to {}. If it isn't in your inbox within a few minutes, look in your spam or junk email folder.") \
    X(answerEmailNoCodeAskedYet,   "Send a code first.") \
    X(answerEmailCodeDigitCount,    "The code has {} digits.") \
    X(answerEmailWrongCodeTriesLeft,     "Wrong code - {} more tries.") \
    X(answerEmailCodeExpired,   "That code is no longer valid - press Send code again.") \
    X(answerEmailConfirmedUpdateEmailsGoTo,     "Update emails now go to {}.") \
    X(answerEmailUpdateEmailsStopped,       "No more update emails.") \
    X(answerEmailTooManyCodesToday,          "Too many codes asked for today - try again tomorrow.") \
    X(answerEmailServiceRefusesAddress,       "The mail service does not take this address.") \
    X(answerAccessLoginNeeded, "Log in first (the page password).") \
    X(answerAccessScreenCodeNeeded,  "This needs the code shown on the clock's screen.") \
    X(answerAccessWrongPassword,       "Wrong password.") \
    X(answerAccessWrongPasswordTryAgainIn,   "Wrong password. Try again in {} seconds.") \
    X(answerAccessTooManyWrongPasswordsTryAgainIn,        "Too many wrong passwords - try again in {} seconds.") \
    X(answerAccessNoCodeShownAskForNew,      "No code is shown on the clock now - ask for a new one.") \
    X(answerAccessWrongCodeTriesLeft,   "Wrong code. Tries left: {}.") \
    X(answerAccessNewCodeIn,    "A new code in {} seconds.") \
    X(answerAccessPagePasswordLength, "The page password has {} to {} letters.") \
    X(answerAccessRequestNotUnderstood,  "Not understood.") \
    X(answerEmailAddressBlocked,       "This address asked not to get emails from JewishClock (the link in our code email). Its owner can allow them again with that link's Undo.") \
    X(answerEmailServiceUnreachable,   "The mail service could not be reached ({}). Try again later.") \
    X(answerEmailServiceError,  "The mail service had a problem - try again in a few minutes.") \
    X(answerEmailServiceAskedToWait,     "The mail service asked the clock to wait - try again in {} minutes.") \
    X(answerEmailStoppedByLink,   "Update emails to {} were stopped by the \"Stop these emails\" link at the bottom of an email. To get them again, enter the address again.") \
    X(answerEmailStoppedExpired, "Update emails to {} ended: the mail service had not heard from this clock for months. To get them again, enter the address again.") \
    X(answerEmailStoppedByService, "The mail service no longer sends update emails to {} for this clock. To get them again, enter the address again.") \
    X(answerRestoreRefused,    "Not restored - nothing was changed. {}.") \
    X(answerRestoreRefusedSettingsOnly, "Not restored - nothing was changed. A restore takes settings only - events come in through the Excel import.") \
    X(answerRestoreRefusedTooLong,    "Not restored - nothing was changed. Too long:\n{}") \
    X(answerRestoreRefusedWrongKindOfValue, "Not restored - nothing was changed. Wrong kind of value:\n{}") \
    X(answerSettingWrongKindOfValue,  "{}: {} expected, {} found.") \
    X(answerValueKindNumber,          "a number") \
    X(answerValueKindTrueOrFalse,     "true or false") \
    X(answerValueKindText,            "text") \
    X(answerValueKindList,            "a list") \
    X(answerValueKindGroup,           "a group of settings") \
    X(answerValueKindNothing,         "nothing") \
    X(answerGregorianMonthOutOfRange,       "month {} - a month is 1 to 12") \
    X(answerMonthHasNoSuchDay,             "{} has no day {} - it has {}") \
    X(answerFebruaryDaysDescription,           "28 days, 29 in a leap year") \
    X(answerDaysCount,             "{} days") \
    X(answerFebruaryNoTwentyNinthNotLeapYear,          "February {} has 28 days, no 29th - {} is not a leap year") \
    X(answerHebrewMonthOutOfRange,       "Hebrew month {} - a month is 1 (Tishrei) to 13 (Adar II)") \
    X(answerHebrewMonthDaysVary,         "29 or 30 days") \
    X(answerNoAdarTwoNotLeapYear,          "{} has no Adar II - it is not a leap year (one Adar)") \
    X(answerNoAdarOneNotLeapYear,          "{} has no Adar I - it is not a leap year (one Adar)") \
    X(answerHebrewMonthHasNoSuchDay,         "{} {} has {} days, no day {}") \
    X(answerYearRange,          "a year from {} to {}") \
    X(answerGregorianYearOutOfRange,          "Gregorian year {} - {}") \
    X(answerHebrewYearOutOfRange,          "Hebrew year {} - {}") \
    X(answerNotADate,          "Not a date: {}") \
    X(answerDateRulesFoundNoDayReportThis,         "the clock's date rules found no day for it in {} - please report this") \
    X(answerOpenEventAndCorrectIt,     "Open the event and correct it.") \
    X(answerFileNamesNoVersionTooOld,      "{} doesn't name the clock software version that made it (files made before 2026-11-15) - too old for version {}. Import it on a clock with an older version, export it again there, and bring that file here") \
    X(answerFileNamesUnknownVersion,        "{} names a version the clock doesn't know ({})") \
    X(answerFileMadeByNewerVersion,          "{} was made by version {}, newer than this clock's ({}) - update the clock first") \
    X(answerFileMadeByTooOldVersion,         "{} was made by version {} - version {} reads data of version {}.x and newer only. Put it on a clock with version {}.x first, export it there, then bring that file here") \
    X(answerAShowWindow, "a show window") \
    X(answerAnswerTooShort, "an answer too short") \
    X(answerNoStatusInAnswer, "an answer without its status") \
    X(answerApiEndpointNotFound, "API Endpoint Not Found") \
    X(answerAppliedUntilRestart, "Applied (until restart)") \
    X(answerBackToClocksOwnIcon, "Back to the clock's own icon") \
    X(answerReplacedIconCouldNotBeRemovedTryAgain, "The clock could not remove the replacement icon - please try again.") \
    X(answerBackupNotMadePrefix, "Backup not made: ") \
    X(answerBackupRestoredRebooting, "Backup restored. Rebooting...") \
    X(answerBrokenLastLetterDropped, "a broken last letter dropped") \
    X(answerCalibrationContent, "Calibration: content") \
    X(answerCalibrationOff, "Calibration off") \
    X(answerCalibrationTestPattern, "Calibration: test pattern") \
    X(answerChoosePlaceAgainChangePlace, "Choose the place again (Change place).") \
    X(answerClockCouldNotStoreThePicture, "The clock could not store the picture") \
    X(answerClockDoesNotKnowTimeYetTryInAMinute, "The clock doesn't know the time yet - try again in a minute.") \
    X(answerClockTimeNotSyncedYetTryAgain, "Clock time not synced yet - try again in a few seconds") \
    X(answerClockUpdatingPagesReloadInAMoment, "The clock is updating its pages - reload in a moment.") \
    X(answerConnectingToNetworkPrefix, "Connecting to \"") \
    X(answerCouldNotEmptyRecycleBin, "Could not empty the recycle bin") \
    X(answerCouldNotSaveThePicture, "Could not save the picture") \
    X(answerDateRulesFoundNoDayBeforeYear, "the clock's date rules found no day for it in ") \
    X(answerDemoStarted, "Demo started") \
    X(answerDemoStopped, "Demo stopped") \
    X(answerEnterItAgainAndPressSaveWifi, "Enter it again and press Save Wi-Fi.") \
    X(answerEnterShorterOneAndPressSaveWifi, "Enter a shorter one and press Save Wi-Fi.") \
    X(answerEventListIsFull, "The event list is full") \
    X(answerExpectedOnTrueOrFalse, "Expected {\"on\": true|false}") \
    X(answerExtraMemoryFreeSeparator, ", psram free ") \
    X(answerFieldNameClocksOwnWifiPassword, "The clock's own Wi-Fi password") \
    X(answerFieldNameEventIconSuffix, " icon") \
    X(answerFieldNameEventIdSuffix, " id") \
    X(answerFieldNameEventOwnIconSuffix, " own icon") \
    X(answerFieldNameEventPictureSuffix, " picture") \
    X(answerFieldNameEventTypeSuffix, " type") \
    X(answerFieldNameLogLevel, "Log level") \
    X(answerFieldNameNetworkPlaceSeparator, " place: ") \
    X(answerFieldNameNetworkTimeZone, "time zone") \
    X(answerFieldNameNetworkTimeZoneRule, "time zone rule") \
    X(answerFieldNameNetworkWordBeforeName, "Network ") \
    X(answerFieldNamePagePassword, "Page password") \
    X(answerFieldNamePagePasswordKind, "Page password's kind") \
    X(answerFieldNamePagePasswordSalt, "Page password's salt") \
    X(answerFieldNameTimeZone, "Time zone") \
    X(answerFieldNameTimeZoneRule, "Time zone rule") \
    X(answerFieldNameUpdateEmailsAddress, "Update emails' address") \
    X(answerFieldNameUpdateEmailsAddressWaitingForCode, "Update emails' address waiting for its code") \
    X(answerFieldNameUpdateEmailsKey, "Update emails' key") \
    X(answerFieldNameUpdateEmailsService, "Update emails' service") \
    X(answerFieldNameUpdateFeed, "Update feed") \
    X(answerFieldNameUpdateKey, "Update key") \
    X(answerFieldNameUpdateKeyVersion, "Update key's version") \
    X(answerIconReplaced, "Icon replaced") \
    X(answerImportSettingsWithValidOne, "Import settings with a valid one.") \
    X(answerIncompletePlace, "Incomplete place") \
    X(answerProblemChangedSinceShown, "Not marked as seen: this problem changed since the page showed it - here it is again") \
    X(answerPlaceLookupFailedTriesAgain, "Not looked up: {}. The clock tries again in {} min.") \
    X(answerPlaceSearchFailedTryAgain, "Search failed: {} - try again") \
    X(answerPlaceSearchTooLong, "The city is too long to search for: {}.") \
    X(answerPlaceSearchTooShort, "Type at least {} letters") \
    X(answerInvalidBackupFormat, "Invalid backup format") \
    X(answerItCouldNotBeOpened, "it could not be opened") \
    X(answerItIsNotTheRightKindOfFile, "it is readable, but not what this file holds") \
    X(answerItemsAfterCount, " item(s)") \
    X(answerKilobytesLeftKeepingRoomForUpdatesShorterAnimationHint, " KB left, keeping room for updates). A shorter animation, or removing pictures no longer needed, makes room.") \
    X(answerKilobytesSeparatorBeforeFree, " KB; ") \
    X(answerLogLevelCommaAlways, ", always") \
    X(answerLogLevelCommaFor, ", for ") \
    X(answerLogLevelCommaUntilClockRestarts, ", until the clock restarts") \
    X(answerLogLevelHourSingular, " hour") \
    X(answerLogLevelHoursPlural, " hours") \
    X(answerLogLevelPrefix, "Log level: ") \
    X(answerCalendarWaitsForWifi, "the clock is not on Wi-Fi - it downloads the calendar once it is") \
    X(answerCalendarWaitsForTime, "the clock does not know the time yet - it downloads the calendar once it does") \
    X(answerWifiNetworkNotFound, "the clock does not hear that network") \
    X(answerWifiPasswordRefused, "the network refused the password") \
    X(answerWifiNoAnswerInTime, "the network did not let the clock on in time") \
    X(answerWifiInSetupMode, "the clock is on its setup Wi-Fi - it tries its networks by itself") \
    X(answerWifiConnectReplaced, "Connect was pressed again meanwhile") \
    X(answerMessageSeparatorBrokenLastLetterDropped, "messageSeparator: a broken last letter dropped") \
    X(answerMissingBody, "Missing body") \
    X(answerMissingId, "Missing id") \
    X(answerMissingMessage, "Missing msg") \
    X(answerMoreThanBeforeCount, "more than ") \
    X(answerNoCityOrTimeZoneInIt, "no city or time zone in it") \
    X(answerNoPlaceOnEarthInIt, "no latitude and longitude on Earth in it") \
    X(answerPlaceNotOnEarthLookedUpAgain, "network {}'s place ({}, {}) is not on Earth - it is looked up again") \
    X(answerNoDiagnosticLogEntriesYet, "(no diagnostic log entries yet)") \
    X(answerNoHealthRecordYet, "(no health record yet - a row is written at the end of each hour)") \
    X(answerNoFrameAvailable, "No frame available") \
    X(answerNoItemsListInIt, "no \"items\" in it") \
    X(answerNoNewerVersionKnownCheckFirst, "No newer version known - check first") \
    X(answerNoPictureWasSent, "No picture was sent") \
    X(answerNoScreenCode, "no screen code") \
    X(answerNoSuchNetwork, "No such network") \
    X(answerNoSuchNetworkLowercase, "no such network") \
    X(answerNoSunsetTimesInIt, "no sunset times in it") \
    X(answerNoUsableDayInItsBeforeCount, "no usable day in its ") \
    X(answerNotAPictureClockCanShow, "Not a picture the clock can show") \
    X(answerNotEnoughRoomForPictureBeforeSize, "Not enough room on the clock for this picture (") \
    X(answerNotFound, "Not found") \
    X(answerNotImportedNothingChanged, "Not imported - nothing was changed.") \
    X(answerNotImportedNothingChangedThenReasons, "Not imported - nothing was changed. ") \
    X(answerNotImportedRanOutOfExtraMemoryExistingEventsUnchanged, "Not imported: ran out of PSRAM partway through - existing events unchanged.") \
    X(answerNotLoggedIn, "not logged in") \
    X(answerNotReadable, "not readable: ") \
    X(answerOnlyStillPictureAnimationsTakeTooMuchRoom, "Only a still picture - animations take too much room on the clock") \
    X(answerPageFilesBeingReplacedByUpdate, "page files being replaced by an update") \
    X(answerPictureFileTooBig, "Picture file too big") \
    X(answerPleaseReportThisSuffix, " - please report this") \
    X(answerProjectNameBrokenLastLetterDropped, "projectName: a broken last letter dropped") \
    X(answerResettingClockRestartsAsNew, "Resetting - the clock restarts as new") \
    X(answerSetupPageEmailForUpdateNoticesLabel, "Email for update notices (optional)") \
    X(answerSetupPagePasswordLabelNoneForOpenNetwork, "Password (none for an open network)") \
    X(answerSeveralUploadsAtOnceTryAgain, "Several uploads at once - try again in a moment") \
    X(answerTheClocksData, "The clock's data") \
    X(answerTheDefaults, "the defaults") \
    X(answerThisBackupSubject, "This backup") \
    X(answerThisFileSubject, "This file") \
    X(answerTimeServerSingular, "time server") \
    X(answerTimeServersAfterCount, " time servers") \
    X(answerTimeServersDefaultsUsedEnterAgainInAdvanced, "). The clock uses the default ones. Enter them again (Advanced).") \
    X(answerTimeServersInSettingsFileNotUsedBefore, "Time servers in the settings file not used (") \
    X(answerTimeServersPlural, "time servers") \
    X(answerUnnamedEvent, "Unnamed event") \
    X(answerUpdateEmailWaitingToGo, "update email waiting to go") \
    X(answerUpdateEmailsStopped, "update emails stopped") \
    X(answerWifiCredentialsClearedRebootingIntoSetupMode, "Wi-Fi credentials cleared. Rebooting into setup mode...")

#define LOG_TEXTS(X) \
    X(logOperationFailing,        "%s failing: %s") \
    X(logOperationWorksAgainAfterFailedAttempts,     "%s works again after %llu failed attempt(s) in %s") \
    X(logRepeatedLineCount,         "%s (+%u like it in %s)") \
    X(logCalendarCacheCouldNotBeOpened, "the calendar's saved copy could not be opened (errno %d) - downloaded anew") \
    X(logCalendarCacheNotReadableJson, "the calendar's saved copy (%u bytes) is not readable JSON: %s - downloaded anew") \
    X(logTimeServerDnsLookupFailing,  "DNS lookup for %s failing: %s (signal %d dBm)") \
    X(logTimeServerQuestionNotSent,  "time question to %s (%s) not sent: %s (signal %d dBm)") \
    X(logTimeServerReplyStreakName,    "Time server reply") \
    X(logHebcalDownloadStreakName,      "Hebcal download") \
    X(logZmanimDownloadStreakName,      "Zmanim download") \
    X(logLocationLookupStreakName,         "Location lookup") \
    X(logTimeRepliesAgreeingOnJumpStreakName,    "Two time replies agreeing on a jump") \
    X(logTimeSyncLeftAsItIs,           "Sync: %+lld ms - left as it is (round trip %lld ms)") \
    X(logSlideHadNothingToShowSkipped,       "round #%u: slide %u had nothing to show by its turn - skipped") \
    X(logTimeSyncCorrectedGradually,        "Sync: %+lld ms - corrected gradually (round trip %lld ms)") \
    X(logTimeJumpNotConfirmed, "a jump of %+.3f s not confirmed: %s says %+lld ms - no jump") \
    X(logTimeSyncStep,           "%s: %s UTC from %s%s, round trip %lld ms") \
    X(logTimeSyncFirstTime,          "first time") \
    X(logTimeSyncFirstTimeConfirmed, "first time (confirmed)") \
    X(logTimeSyncClockSetConfirmed,       "clock set (confirmed)") \
    X(logTimeServerKissOfDeath,        "%s answered kiss-o'-death \"%s\"") \
    X(logTimePacketDroppedNotFromServerAsked,  "Dropped a packet from %s (%d bytes) - not the server asked") \
    X(logUpdateTrialPassedKept,    "new firmware %s passed its trial - kept") \
    X(logUpdateTrialFailedGoingBack,    "new firmware %s failed its trial (no stable Wi-Fi: %s) - going back to the previous version") \
    X(logUpdateTrialPassedButNotMarkedKept,     "new firmware %s passed its trial but could not be marked as kept (%s) - the next start may go back") \
    X(logUpdateRejected,    "update rejected: %s") \
    X(logUpdateRejectedDetails,  "... signature: %s; package %s, %u bytes in of %u, part %d, entry %s %u bytes %u left, free %u") \
    X(logSignatureCheckNotReachedOrFine,     "not reached or fine") \
    X(logSignatureNoUpdateKey,          "no update key") \
    X(logSignatureKeyUnreadable,  "the key (%u bytes) unreadable, code %d") \
    X(logSignatureUnreadable,     "unreadable (%u bytes), code %d") \
    X(logSignatureDoesNotMatchKey,       "does not match the key (another key, or changed bytes)") \
    X(logOnlineUpdateFeedAnswered404,         "the feed answered 404; its repository %d") \
    X(logOnlineUpdateFeedAnswered,    "the feed answered %d, %u bytes") \
    X(logOnlineUpdateFeedAnswerNotReadable,  "update feed answer not readable: %s") \
    X(logOnlineUpdateFeedCheckStreakName,     "Asking the update feed") \
    X(logOnlineUpdateDownloading,  "downloading update %s") \
    X(logOnlineUpdateAutomaticAtNight,    "automatic update at night") \
    X(logOnlineUpdateNightMoment,         "tonight's check for a new version to install: %02d:%02d") \
    X(logOnlineUpdateNightNothingToInstall, "night check: no newer version to install") \
    X(logOnlineUpdateNightTryNotSaved,    "automatic update at night not tried: when it was tried could not be saved (%s) - after its restart it would be tried again and again") \
    X(logOnlineUpdateNotTakenYet,        "update %s on the feed not taken yet: %s") \
    X(logOnlineUpdateDownloadAnswered, "download answered %d, length %d") \
    X(logPictureNotSixteenBit,       "ERROR: '%s' is not a 16-bit BMP. Must be 16.") \
    X(logPictureUnsupportedCompression,    "ERROR: '%s' has unsupported compression %d. Must be 0 or 3.") \
    X(logPictureInvalidHeight,         "ERROR: BMP '%s' height %d is invalid. Must be 1-%dpx.") \
    X(logPictureUnsupportedBitfieldMasks,          "ERROR: BMP '%s' has unsupported BI_BITFIELDS masks (R:0x%X, G:0x%X, B:0x%X).") \
    X(logNoSettingsFileUsingDefaults,      "No config file \u2014 using defaults") \
    X(logCalendarCacheOlderFormatIgnored,    "Cache from an older format - ignored, will download") \
    X(logHebcalAnswerUnusableKeepingOldCalendar,    "Hebcal fetch returned HTTP 200 but no usable calendar - keeping the old one, not caching.") \
    X(logZmanimAnswerHadNoSunsetTimes,    "Zmanim response had no sunset times - will retry") \
    X(logZmanimParseError,  "Zmanim parse error: %s") \
    X(logWifiIpLostWhileConnected,            "Detected IP loss while in connected state. Re-initiating connection.") \
    X(logWifiConnectionTimedOutRevertingToOwnWifi,        "Connection attempt timed out. Reverting to AP.") \
    X(logWifiRoamScanFailed,    "roam scan: %s (code %d)") \
    X(logWifiRoamScanResult,          "roam scan: on %s at %d dBm; seen %s-> %s") \
    X(logWifiSignalWeak,        "signal weak: rssi=%d dBm") \
    X(logWifiSignalRecovered,   "signal recovered: rssi=%d dBm after %lus weak (lowest %d dBm)") \
    X(logWifiDisconnectedEvent,  "[EVENT] Disconnected (Reason: %d)") \
    X(logWifiReconnected,   "reconnected #%u rssi=%d ap=%s ch=%d ip=%s") \
    X(logTimeServerNextServerTried,     "%s: %s - trying %s next") \
    X(logTimePacketSent,           "Packet sent to %s") \
    X(logTimeServerRestingNotAsked,           "%s not asked for %lld s (%s)") \
    X(logTimeAllServersResting,     "every time server resting or asked within the last minute: the next question in %lld s, to %s") \
    X(logTimeAllServersRefused,     "every time server refused the clock (kiss-o'-death) - none asked until the list changes") \
    X(logTimeServerCheckingInternetBeforeBlaming,       "%s: %s - checking the internet before blaming it") \
    X(logTimeServerMarkedNotRecommended,         "%s not recommended from now (%s): asked last, once a day") \
    X(logTimeServerStillNotRecommended,   "%s still not recommended (%s): its good days counted from zero again") \
    X(logTimeServerGoodDayCounted,        "%s (not recommended) answered well: good day %u of %u") \
    X(logTimeServerRecommendedAgain, "%s recommended again: %u good days") \
    X(logTimeServerDailyCheck,     "the daily question to %s (not recommended, %u of %u good days)") \
    X(logTimeServerTroubleFileUnreadable, "%s unreadable - no time server marked") \
    X(logTimeReasonNoAnswer,     "no answer") \
    X(logTimeReasonNoAddress,  "no address for its name") \
    X(logTimeReasonAnsweredNotToQuestion,    "answered, never to the question asked") \
    X(logTimeReasonSecondOpinion,     "a second opinion") \
    X(logTimeReasonBestOneFree,   "the best one free") \
    X(logTimeServerDeniedNotAskedAgain,         "%s answered kiss-o'-death %s: not asked for %lld days (a restart doesn't change that), then one question again") \
    X(logTimeServerAnswersAgainAfterRest,  "%s answers again (after %s)") \
    X(logTimeServerNotBlamedNameServiceDown, "%s: no address for its name - the name service doesn't answer, the internet does: no time server counted against") \
    X(logTimeServerNotBlamedNamesUntold,     "%s: no address for its name - whether names work could not be told: not counted against it") \
    X(logTimeServerUsingRememberedAddress,   "%s: its remembered address %s used while names don't work") \
    X(logTimeNoRememberedAddressWaitingForNames, "no time server has a usable remembered address - waiting for names to work") \
    X(logTimeServerRememberedAddressSilent,  "%s: silent at its remembered address %s - that address is forgotten") \
    X(logTimeServerNotBlamedInternetDown,      "%s: %s - and the internet doesn't answer either: not counted against it; waiting for the internet") \
    X(logInternetAnswersAgainAskingTimeNow,   "the internet answers again - asking for the time now") \
    X(logNamesWorkAgainAskingTimeNow,         "names work again - asking for the time now") \
    X(logTimeNextRegularQuestion,    "the next regular question in %lld s") \
    X(logTimeCountryPoolSet,    "country pool: %s.pool.ntp.org") \
    X(logTimeCountryPoolCleared, "country pool cleared (using global pool.ntp.org)") \
    X(logInternetCheckStreakName,         "Internet check") \
    X(logInternetCheckNothingAnswered,           "nothing answered") \
    X(logInternetCheckAnsweredInItsPlace,        "answered %d instead of %d - something between the clock and the internet (a login page, a filter)") \
    X(logInternetCheckNoPingAnswer,       "no ping answer from %s within %lld ms") \
    X(logInternetCheckPingNotSent,        "ping not sent (%s)") \
    X(logInternetCheckPingBlockedHere,    "this network answers no ping while the web check works: the web check from now on (ping tried again in %lld h, and on another network)") \
    X(logInternetCheckPingAnswersAgain,   "ping answers again on this network (%s)") \
    X(logInternetCheckStartedAfter,       "internet check started, after %s") \
    X(logInternetCheckAskedByMore,        " (and %d more asked for it)") \
    X(logInternetCheckAskerTimeServer,          "a time server did not answer") \
    X(logInternetCheckAskerTimeServerName,      "a time server's name had no address") \
    X(logInternetCheckAskerCalendarDownload,    "the calendar download got no answer") \
    X(logInternetCheckAskerPlaceLookup,         "a place lookup got no answer") \
    X(logInternetCheckAskerUpdateFeed,          "the update feed did not answer") \
    X(logInternetCheckAskerUpdateDownload,      "the update download got no answer") \
    X(logInternetCheckAskerMailService,         "the update email service did not answer") \
    X(logInternetCheckAskerEarlierCheck,        "the earlier check found no internet or no names, watching until it answers") \
    X(logBackupNameServersNotSet,         "the backup name servers (DNS) were not set: %s") \
    X(logNameServiceStreakName,           "Name service (DNS)") \
    X(logNameCheckNotAsked,               "not asked (the network task took no question)") \
    X(logNameCheckNotAskedBecause,        "not asked (%s)") \
    X(logNameCheckNoAddressAfter,         "%s: no address (after %lld ms)") \
    X(logNameCheckNoAnswerWithin,         "%s: no answer within %lld s") \
    X(logNameCheckCouldNotTell,           "whether names work could not be told: %s") \
    X(logNameCheckEveryNameFromMemory,    "every check name answered from the clock's memory") \
    X(logServiceAsksClockToWait,           "%s asks the clock to wait %ld s (HTTP %d)") \
    X(logServerWaitKeptAcrossRestart,      "%s: asked to wait before the restart - %lld s left") \
    X(logServerWaitsFileUnreadable,        "%s unreadable - no server's wait kept") \
    X(logHealthRecordStarted,              "health record: %u bytes in its file, %u in the previous one, a sample every %u s") \
    X(logHealthRecordWriteStreakName,      "Health record write") \
    X(logHealthRecordFileNotItsOwnText,    "not the plain text the health record writes (byte %u of the last %u read)") \
    X(logHealthRecordFileCouldNotBeRead,   "the end of it could not be read (%u of %u bytes)") \
    X(logHealthRecordNotWrittenThisStart,  "health record: %s could not be moved aside - nothing is written to it until the next start") \
    X(logHealthRecordHoursLost,            "health record: %u hour(s) before this one could not be written and are lost") \
    X(logHealthRecordNewFileNotStarted,    "health record: the columns changed but the earlier file could not be put aside (%s) - it stays as it is") \
    X(logHealthRecordColumnsChanged,       "health record: %s has other columns than this version writes - kept whole as %s, a new file starts") \
    X(logHealthRecordCleanStreakName,      "Health record clean-up") \
    X(logHealthRecordCleanStepMemory,      "memory for the copy") \
    X(logHealthRecordCleanStepWritingCopy, "writing the copy") \
    X(logHealthRecordCleanStepRenamingCopy, "renaming the copy") \
    X(logHealthRecordCleanStepRemovingEmptied, "removing the emptied file") \
    X(logHealthRecordCleanStepRemovingPrevious, "removing the previous file") \
    X(logHealthRecordCleanCopyPurpose,     "the health record's clean-up copy") \
    X(logHealthRecordCleaned,              "health record: %s rewritten without the rows older than %d days (%u -> %u bytes)") \
    X(logHealthRecordTrimmedToCap,         "health record: %s trimmed to stay within its size limit, the oldest rows dropped (%u -> %u bytes)") \
    X(logHealthRecordRowLonger,            "health record: a row of %u bytes is longer than the %u the size limit was planned for - fewer than %d days fit") \
    X(logHealthRecordTooManyValues,       "BUG: more than %d health values registered - %s is not recorded") \
    X(logHealthRecordNameTooLong,          "BUG: health value name %s is longer than %d letters - it is not recorded") \
    X(logHealthRecordLineCut,              "BUG: a health record line did not fit in %u bytes - its end is cut") \
    X(logUpdateEmailSent,          "update email sent: %s %s") \
    X(logNearbyWifiHasClocksName,     "another Wi-Fi network nearby has this clock's name: \"%s\"") \
    X(logEmailServiceAnswer,        "mail service: %s -> %s") \
    X(logTimeSeenFileIgnored,   "Ignoring %s: \"%s\"") \
    X(logCalendarFetchConditionsMetRequesting,       "Fetch conditions met. Requesting in background: %s") \
    X(logPlaceLookedUpForNetwork,     "network %d looked up: %s, %s (%s)") \
    X(logPlaceSearchFailed, "place search failed: %s") \
    X(logSaveFailedPreviousFileKept,     "save of %s failed: %s - the previous file kept") \
    X(logFileUnreadableMovedAside,       "%s unreadable (%s) - moved to %s; the clock goes on without it") \
    X(logFileUnreadableCouldNotBeMovedAside, "%s unreadable (%s) and could not be moved aside - it will not be written over") \
    X(logStorageOpenedOnSecondTry,     "the storage could not be opened at the first try - opened at the second") \
    X(logStorageErasedAfterTwoFailedOpens, "ERROR: the storage could not be opened (twice) - it was erased: settings, events and pictures are gone") \
    X(logSettingsSaveStreakName,     "Saving the settings") \
    X(logBootSummary,           "firmware=%s reset=%s(%d), before it: %s; free: heap %u, psram %u, flash %u of %u") \
    X(logRestarting,        "restarting: %s (up %s, heap %u)") \
    X(logGoingBackToPreviousFirmware,       "going back to the previous firmware: %s") \
    X(logCouldNotGoBackToPreviousFirmware, "could not go back to the previous firmware (%s)") \
    X(logRestartReasonAsked,          "asked") \
    X(logRestartReasonClockRenamed,        "the clock renamed in Settings") \
    X(logRestartReasonWifiNetworksForgotten, "every Wi-Fi network forgotten") \
    X(logRestartReasonClocksOwnWifiPasswordChanged,     "the clock's own Wi-Fi password changed") \
    X(logRestartReasonBackupRestored,       "backup restored") \
    X(logRestartReasonUpdateReceived, "update received - starting it on trial") \
    X(logRestartReasonFactoryReset,   "factory reset") \
    X(logRestartRequestsStillRunning, "restart: %d request(s) still running after %lld ms - restarting anyway") \
    X(logRestartReasonOnlineUpdateDownloaded,   "online update downloaded - starting it on trial") \
    X(logRestartReasonSetupPageNetworkSaved,     "setup page: a network saved") \
    X(logRestartReasonNewFirmwareFailedTrial,    "new firmware failed its trial") \
    X(logBootBeforeNothingKnownPowerOn, "nothing known (power on)") \
    X(logBootBeforeUpInStep,    "up %s, in step %s") \
    X(logBootBeforeUpBetweenSteps, "up %s, between steps") \
    X(logLockWaitedTooLong,       "%s lock: waited %lld ms in %s (line %d) - held by %s (line %d, task %s)") \
    X(logLockHeldTooLong,       "%s lock: held %lld ms by %s (line %d, task %s)") \
    X(logUpdateUploadStarted, "upload started: %s, %u bytes (flash free %u, signal %d dBm)") \
    X(logUpdateWebFilesInstalled,  "installed %d changed web files (removed %d old) for version %s - in use now") \
    X(logUpdateWebFilesStillBeingSent,       "%u web file(s) still being sent to a browser (first %s) - put in place as soon as that ends") \
    X(logUpdateWebFileInstallFailed,     "could not install web file %s: rename failed, errno %d (%u bytes waiting; old one %s; flash free %u)") \
    X(logLogLostLines,        "the log lost %u line(s) (%u bytes) before this one: %s") \
    X(logOperationStillFailing,   "%s still failing after %llu attempt(s), now: %s") \
    X(logWebRequestRefused,     "%d to %s %s from %s: %.90s (body %u bytes, %s)") \
    X(logWifiDisconnectedWithReason, "disconnected: reason %d %s (network \"%s\", signal %d dBm)") \
    X(logWifiMoreDisconnectsBeforeThat, "(and %u more disconnects just before that)") \
    X(logUnknownInBrackets, "(unknown)") \
    X(logWifiJoiningKnownNetworksStreakName,        "Joining the known networks") \
    X(logClocksOwnWifiCouldNotStart,     "the clock's own Wi-Fi \"%s\" could not start (%s; password %u characters, channel %d)") \
    X(logAccessPointActiveAtAddress, "AP active at %s") \
    X(logAccessPointActiveAtAddressWithName, "AP '%s' active at %s") \
    X(logAnUnnamedVersion, "an unnamed version") \
    X(logAnswerBytesAndBeginning, "%s (%u bytes, begins \"%s\")") \
    X(logAskingUpdateFeedWithRunningVersionAndKey, "asking the update feed %s (running %s, key %s)") \
    X(logBackToRealTime, "back to real time (%lld)") \
    X(logBugEventsSaveTurnTakenWithEventsLockHeld, "BUG: the events' save turn taken with the events lock held (%s, line %d) - may hang") \
    X(logBugSettingsSavedWithSettingsLockHeld, "BUG: the settings saved with the settings lock held - may hang") \
    X(logSettingsSaveSkippedClockRestarting, "settings not saved: the clock restarts with the ones it was reset or restored to") \
    X(logCalculationResultTitle, "calc %s") \
    X(logCalendarCacheClearedRefreshForcedByRequest, "Manifest cleared and refresh forced via API.") \
    X(logCalendarCacheEmptyOrFailedToLoad, "Manifest cache empty or failed to load") \
    X(logCalendarCacheFileDeletedByRequest, "Cache file deleted via API.") \
    X(logCalendarCacheLoadedEntries, "Manifest cache loaded (%u entries)") \
    X(logCalendarCheckingFetchLogic, "Update: Checking fetch logic. s_forceRefresh=%d, lastFetchMs=%lld, nowMs=%lld") \
    X(logCalendarContentOrderOrFrequencyChangedNewBatch, "Calendar Content order/frequency changed - new batch from the next slide") \
    X(logCalendarFetchCheckNeedsMoreData, "Fetch check: needsMoreData=%d (empty: %d, todayExists: %d, lastDate: %s, endDate: %s), force=%d") \
    X(logCalendarFetchSuccessfulDays, "Fetch successful: %u days.") \
    X(logCalendarUpdateExitingNoTimeAvailable, "Update() exiting: NTPManager::getDateTime() returned false.") \
    X(logCalendarUpdateRunning, "Update() running...") \
    X(logCheckOfServerResult, "Check of %s: %s %s") \
    X(logClockNotConnectedToInternet, "the clock is not connected to the internet") \
    X(logClockRenamedInSettingsRestarting, "the clock renamed to \"%s\" in Settings - restarting with it") \
    X(logClocksOwnWifiGotItsOwnPassword, "the clock's own Wi-Fi got its own password") \
    X(logClocksOwnWifiPasswordChangedRestarting, "the clock's own Wi-Fi password changed in Settings - restarting with it") \
    X(logClocksOwnWifiPasswordInSettingsNotUsableNewOne, "the clock's own Wi-Fi password in the settings is not usable (%s) - a new one") \
    X(logClocksOwnWifiPasswordKeptInSettings, "the clock's own Wi-Fi password kept in the settings") \
    X(logCodeShownOnScreen, "a code on the screen (%s)") \
    X(logConnectPressedForNetwork, "Connect pressed for \"%s\"") \
    X(logConnectionAttemptFailedRetrying, "Connection attempt %d failed (Reason: %d). Retrying...") \
    X(logConnectionGoneWithoutAWordJoiningAgain, "connection gone without a word (Wi-Fi status %d, address %s) - joining again") \
    X(logConnectionLostAttemptingToReconnect, "Connection lost from STA_CONNECTED state. Attempting to reconnect...") \
    X(logConnectionTimedOutRetrying, "Connection timed out (Attempt %d). Retrying...") \
    X(logDataTraceCalendarHebrewDateParashaDafMishna, "[DataTrace] /api/calendar: HDate=%s, Parasha=%s, Daf=%s, Mishna=%s") \
    X(logDebugRequestForRootPageFromAddress, "Debug: Request GET / from IP: %s") \
    X(logDebugStatusNetworkSyncedOffsetHebrewDate, "Status: SSID=%s, Synced=%s, Offset=%s, HDate=%s") \
    X(logDemoFinished, "Demo finished") \
    X(logDemoStartedSlides, "Demo started: %u slides") \
    X(logDiagReconnectChainTook, "Diag: reconnect #%u chain (AP+server) took %u ms") \
    X(logDiagnosticLineFormat, "uptime=%lld clock=%s [%s] %s%s\r\n") \
    X(logDiscardedWaitingWebFilesOfOtherVersion, "discarded waiting web files of version %s (running %s)") \
    X(logDisconnectReasonFatal, "Disconnect reason %d is considered fatal.") \
    X(logDisconnectReasonRecoverable, "Disconnect reason %d is considered recoverable.") \
    X(logRestartWaitingWritesListFull, "BUG: more than %d waiting writes registered for restarts - one is not written before a restart") \
    X(logCalendarForAnotherPlaceDownloadingAgain, "the saved calendar is for another place (%s) than the clock's (%s) - downloading it again") \
    X(logPrayerTimesForAnotherPlaceLeftOut, "prayer times asked for %s left out: the calendar is for %s") \
    X(logWifiReportNotAboutThisJoin, "Disconnect reason %d for \"%s\" is not about joining \"%s\" now - left as it is") \
    X(logWifiAddressForAnotherNetworkIgnored, "An address for \"%s\" is not this join's - the clock is joining \"%s\"") \
    X(logDisplayReadyBrightness, "Display ready. Brightness %.1f%% (duty %u)") \
    X(logDownloadedBytes, "downloaded %u bytes") \
    X(logDroppedReplyFromServerWithReason, "Dropped a reply from %s: %s") \
    X(logDurationDays, "%.1f days") \
    X(logDurationForPrefix, "for ") \
    X(logDurationHours, "%.1f h") \
    X(logDurationMinutes, "%lld min") \
    X(logDurationSeconds, "%lld s") \
    X(logDurationUntilRestart, "until restart") \
    X(logErrorInitFailedContinuingWithoutDisplay, "[ERROR] Init failed. Continuing without display.") \
    X(logErrorStartServerBeforeBeginRoutesNotRegistered, "[ERROR] startServer() called before WebUI::begin() - routes not registered") \
    X(logEventAfterSunsetSetSoDatesMatch, "Event '%s': after sunset set to %s (the dates match that way)") \
    X(logEventDateIsNoDateNotShown, "\"%s\": its %s date %d/%d/%d is no date - not shown (please open the event and check it)") \
    X(logEventGotIpAddress, "[EVENT] Got IP: %s") \
    X(logEventPhysicalLinkEstablished, "Event: Physical Link Established (ap=%02X:%02X ch=%d rssi=%d ps=%d tx=%d/4 dBm)") \
    X(logEventsRestoredFromRecycleBin, "restored %d event(s) from the recycle bin") \
    X(logEveryNetworkForgottenInSettingsRestartingIntoSetupMode, "every network forgotten in Settings - restarting into setup mode") \
    X(logExcelImportDone, "Excel import by %s: %d events in place of %d, %u with a warning (file made by %s)") \
    X(logExistingMessageFoundStateTransitioning, "  -> Existing message found. State -> TRANSITIONING") \
    X(logDone, "done") \
    X(logFactoryResetIncomplete, "factory reset (firmware %s) NOT complete: %d files erased, %d could not be; default settings: %s; events emptied: %s") \
    X(logFactoryResetFilesErasedDefaultSettingsWritten, "factory reset (firmware %s): %d files of the clock's own erased, default settings written") \
    X(logFactoryResetRequestedFromPage, "factory reset requested from the page") \
    X(logFailedQuestionsCount, "%u failed question(s)") \
    X(logFailedToOpenDirectory, "%sFailed to open directory: %s") \
    X(logFailedUpdateNoticeSeenInSettings, "the failed update's notice: seen (Settings)") \
    X(logFailedWillRetry, "FAILED - will retry") \
    X(logFatalErrorAfterRetriesTriggeringSetupMode, "Fatal error %d detected after %d retries. Triggering AP.") \
    X(logFatalInitFailedWatchdogWillRebootAndRetry, "[FATAL] Init failed - watchdog will reboot in %u s and retry") \
    X(logFileCouldNotBeRemovedFlashFree, "%s could not be removed: errno %d, flash free %u") \
    X(logFileOpenInAnotherTaskWaited, "%s %s: open in another task - waited %lld ms") \
    X(logFileRefusedAfterWaiting, "%s %s: refused after waiting %lld ms (errno %d%s)") \
    X(logFileUnreadableStoppedNotShown, "%s (%u bytes) unreadable: %s - \"stopped\" not shown") \
    X(logFileWithPurposeCouldNotBeRemovedFlashFree, "%s (%s) could not be removed: errno %d, flash free %u") \
    X(logFilesystemIsEmpty, "  Filesystem is empty.") \
    X(logFilesystemListingDirectory, "%sDIR : %s") \
    X(logFilesystemListingFile, "%sFILE: %s (%u bytes)") \
    X(logFilesystemListingHeader, "--- Filesystem Listing ---") \
    X(logFilesystemMountedFreeBytes, "LittleFS mounted. Free: %u bytes") \
    X(logFinalizingTransitionNewScrollPosition, "Finalizing transition. New scrollX: %d") \
    X(logForgettingAllWifiCredentialsAndRebooting, "Forgetting Wi-Fi credentials (all networks) and rebooting...") \
    X(logFrameNotInPicture, "frame %d not in picture '%s' (%d frames, %d px wide)") \
    X(logFrameTiming, "Frame timing: blit=%luus, total=%luus, render=%luus, scrollX=%d") \
    X(logHebcalFetchFailed, "Hebcal fetch failed: %s") \
    X(logCalendarOutOfDate, "calendar out of date (said in Settings): %s") \
    X(logCalendarUpToDateAgain, "calendar up to date again") \
    X(logHebcalHebrewDateNotReadable, "Hebcal's Hebrew date for %s not readable: \"%s\"") \
    X(logHebrewDateHebcalAndOwnCalculationDiffer, "Hebrew date of %s: Hebcal %d/%d/%d, own calculation %d/%d/%d - Hebcal's used") \
    X(logHebrewDateResolved, "Hebrew date -> %d/%d at %s (mode=%d, source=%s, today sunset=%s tzeit=%s)") \
    X(logHttp200WithUnusableAnswer, "HTTP 200 with an unusable answer") \
    X(logHttpAnswerCodeFromAddressAfterMilliseconds, "HTTP %d from %s after %lld ms") \
    X(logHttpGetCompletedWithCode, "HTTP GET completed with code: %d") \
    X(logHttpServerStarted, "HTTP server started.") \
    X(logHttpStatusPrefix, "HTTP ") \
    X(logIconBackToClocksOwnPicture, "%s back to the clock's own picture") \
    X(logIconReplacedWithSizeDetails, "%s replaced (%dx%d, %d frame(s), %u bytes)") \
    X(logJoiningNetworkAskedFor, "joining \"%s\" (asked for)") \
    X(logJoiningNetworkAttemptWithScanDetails, "joining \"%s\" (attempt %d; scan saw %d networks; heard %s)") \
    X(logKissOfDeathRateRepeated, "kiss-o'-death RATE x%u") \
    X(logLatestTimeSeenSaved, "Latest time seen saved: %lld") \
    X(logLearnedRoomBrightnessEdgesMovedIn, "learned room edges moved in: dark %.1f -> %.1f%%, light %.1f -> %.1f%% (%u days: %.1f..%.1f%%)") \
    X(logLightSensorFoundAndStarted, "BH1750 sensor found and initialized.") \
    X(logLightSensorNotAnswering, "the BH1750 doesn't answer") \
    X(logLightSensorNotFound, "BH1750 not found (I2C 0x%02X, SDA=GPIO%d SCL=GPIO%d) - asked for again every minute") \
    X(logLightSensorFoundLater, "BH1750 found after all - its readings are used again") \
    X(logLightSensorFaultyFixedLevel, "automatic brightness held at the fixed level: %s") \
    X(logLightSensorWorksAgainAutomatic, "the light sensor's readings can be used again - automatic brightness back") \
    X(logLightSensorReadingTitle, "Light sensor reading") \
    X(logLocationLookupNotOnThatNetwork, "place lookup for network %d dropped: the clock is on network %d now") \
    X(logLocationLookupAnswerForEarlierConnection, "place lookup for network %d: the answer came after its connection ended - not used, asked again") \
    X(logLocationLookupRequestedForNetwork, "Location lookup requested for network %d.") \
    X(logLocationLookupResult, "Location lookup: %s") \
    X(logLocationLookupStartedForNetwork, "Location lookup for network %d started.") \
    X(logLogFileCouldNotBeStartedAnewKeepsGrowing, "the log's file could not be started anew (%s) - it grows on") \
    X(logLogLevelChangedForDuration, "level %s %s") \
    X(logLogLevelTimeIsUpBackToInfo, "level %s: its time is up - back to info") \
    X(logLoginsLastUntilRestartNoKeyInChipStorage, "no key in the chip's NVS: logins last until a restart") \
    X(logLoopStateOverlayTimeAndAccessPoint, "Loop State: showOverlay=%s, hasTime=%s, isApActive=%s") \
    X(logMdnsDiagBeginFailed, "[MdnsDiag] MDNS.begin() FAILED") \
    X(logMdnsDiagInitEnter, "[MdnsDiag] performMdnsInit ENTER, host='%s', localIP=%s, softAPIP=%s, mode=%d, attempt=%u") \
    X(logMdnsDiagRecheckNotScheduled, "[MdnsDiag] mDNS recheck NOT scheduled: hasStaConnection=%d g_mdnsRunning=%d attemptsSoFar=%u") \
    X(logMdnsDiagRecheckScheduled, "[MdnsDiag] mDNS recheck scheduled for host='%s' at +500ms (attemptsSoFar=%u)") \
    X(logMdnsDiagSkippingInitWifiAddressZero, "[MdnsDiag] Skipping init, WiFi IP is 0.0.0.0") \
    X(logMdnsReinitFailed, "reinit FAILED host=%s attempt=%u (ip %s, own Wi-Fi %s, mode %d, heap %u)") \
    X(logMdnsReinitOk, "reinit OK host=%s attempt=%u") \
    X(logMdnsTierOneRefreshFired, "tier1 refresh fired") \
    X(logMessageAggregatorStateElementsAndIds, "Aggregator State: elements=%u, msgId=%u, lastId=%u") \
    X(logMessageElementTypeAndContent, "  - Element %d: type=%d, content='%s'") \
    X(logMillisecondsClosingBracket, " ms)") \
    X(logMillisecondsFromClocksTime, " ms from the clock's time") \
    X(logNameLookupFailedStreak, "DNS failed for %s (streak=%llu): %s") \
    X(logNameLookupWorksAgainAfterFailedAttempts, "DNS lookup for %s works again after %u failed attempt(s)") \
    X(logNameResolvedToAddress, "Resolved %s -> %s") \
    X(logNameServerForSetupPagePopupDidNotStart, "its name server (the setup page's pop-up) did not start") \
    X(logNameServerGaveNoAddress, "the name server gave no address (no such name, or no answer)") \
    X(logNetworkErrorAddressInUse, "ERR_USE address in use") \
    X(logNetworkErrorAlreadyConnected, "ERR_ISCONN already connected") \
    X(logNetworkErrorAlreadyConnecting, "ERR_ALREADY already connecting") \
    X(logNetworkErrorBufferError, "ERR_BUF buffer error") \
    X(logNetworkErrorConnectionAborted, "ERR_ABRT connection aborted") \
    X(logNetworkErrorConnectionClosed, "ERR_CLSD connection closed") \
    X(logNetworkErrorConnectionReset, "ERR_RST connection reset") \
    X(logNetworkErrorIllegalArgument, "ERR_ARG illegal argument") \
    X(logNetworkErrorIllegalValue, "ERR_VAL illegal value") \
    X(logNetworkErrorInProgress, "ERR_INPROGRESS in progress") \
    X(logNetworkErrorLowLevelInterface, "ERR_IF low-level netif error") \
    X(logNetworkErrorNoRoute, "ERR_RTE no route") \
    X(logNetworkErrorNotConnected, "ERR_CONN not connected") \
    X(logNetworkErrorOutOfMemory, "ERR_MEM out of memory") \
    X(logNetworkErrorTimeout, "ERR_TIMEOUT timeout") \
    X(logNetworkErrorUnknownCode, "err %d") \
    X(logNetworkErrorWouldBlock, "ERR_WOULDBLOCK would block") \
    X(logNetworkListForPageNamesFound, "network list for the page: %d names (%d access points)") \
    X(logNetworkListForPageScanCouldNotStart, "network list for the page: scan could not start") \
    X(logNetworkListForPageScanResult, "network list for the page: scan %s (code %d)") \
    X(logNetworkListScanGaveNoResult, "gave no result") \
    X(logNetworkLookupCameAfterPlaceWasSetPlaceKept, "network %d: a lookup came after the place was set - the place set is kept") \
    X(logNetworkNotHeard, "not heard") \
    X(logNetworkPlaceForgottenNetworkChanged, "network %d's place forgotten (network changed)") \
    X(logNetworkPlaceSet, "network %d -> %s, %s (%s, rule %s)") \
    X(logNetworkPlaceSetTo, "network %d set to %s, %s (%s)") \
    X(logNetworkScanCouldNotStartTryingNetwork, "network scan could not start - trying \"%s\"") \
    X(logNetworkScanRequestedByPageStartingAsyncScan, "SSID scan requested by UI; starting new async scan...") \
    X(logNetworkTaskRefusedTimeQuestion, "lwIP refused the question (%s)") \
    X(logNewBatchItemsAndMemory, "New batch #%u: %u items | freeHeap=%u maxAllocHeap=%u") \
    X(logNewClockIdForUpdateEmails, "a new clock id for the update emails (none kept)") \
    X(logNewFirmwareOnTrialNeedsWifiThenUptime, "new firmware %s on trial: needs Wi-Fi within %lu s, then %lu s up") \
    X(logNewMessageAnalyzedWidthAndDirection, "  -> New message analyzed. Width: %d, RTL: %s") \
    X(logNewMessageIdSendingElementsToDisplay, "New message ID. Sending %d elements to DisplayManager:") \
    X(logNoClockIdStorageCouldNotBeUsed, "no clock id: the chip's NVS could not be used (%s, namespace \"%s\")") \
    X(logNvsKeyNotWritten,               "the chip's NVS: \"%s\" not written (namespace \"%s\")") \
    X(logNvsKeyNotRemoved,               "the chip's NVS: \"%s\" not removed (namespace \"%s\")") \
    X(logSettingsLostAtRestart,          "settings changes lost: the clock restarted while their save still failed (since %s: %s) - said in Settings") \
    X(logProblemOkSeenInSettings,        "problem \"%s\": 'OK, seen' in Settings for %llu time(s), %u different reason(s) - off the clock's screen") \
    X(logProblemPutRightNotSeenYet,      "problem \"%s\" put right after %llu time(s) - listed in Settings until 'OK, seen'") \
    X(logNoExtraMemoryForPicture, "no PSRAM for picture '%s' (%d x %d, %u bytes asked, %u free, largest %u)") \
    X(logNoExtraMemoryToShrinkPictureDrawnCutInstead, "no PSRAM to shrink '%s' to %d px high (%u bytes asked, %u free, largest %u) - drawn cut instead") \
    X(logNoMemoryForScreenFramebuffer, "no memory for its framebuffer") \
    X(logNoMessageFromService, "(no message)") \
    X(logNoPreviousFirmwareKeepingCurrent, "no previous firmware to go back to - keeping %s") \
    X(logNoResultWithinFifteenSeconds, "no result within 15 s") \
    X(logNoRunningPartitionPrefix, "no running partition, ") \
    X(logNoTimeAnswerWithinSeconds, "no answer within %lld s") \
    X(logNoTimeReplyWithinWaitAbandoningWillRetry, "No reply within %lldms - abandoning attempt, will retry") \
    X(logNotSet, "Not Set") \
    X(logOlderFirstOpinionOnTimeJumpNoLongerCounts, "an older first opinion on a jump (%lld s ago) no longer counts") \
    X(logOlderVersionInstalledWithEraseEverythingButWifiErased, "older version installed with erase: everything but Wi-Fi erased") \
    X(logOnlineUpdateNotInstalledWithDownloadDetails, "online update %s not installed: %s (download: %s, %u of %u bytes in %s, signal %d dBm)") \
    X(logOnlineWordPrefix, "online ") \
    X(logOnlyNonIpv4AddressCame, "only a non-IPv4 address came") \
    X(logOpeningStorageNamespace, "opening its namespace") \
    X(logOpeningTheFile, "opening the file") \
    X(logOperationFailedErrorAndFlashFree, "%s failed, errno %d, flash free %u bytes") \
    X(logOutOfMemoryLoadingEventsKeptSome, "Out of memory loading events - kept %d of %d") \
    X(logOwnWifiWasSetupNameRenamedToClocks, "Own Wi-Fi was the setup one - renamed to the clock's") \
    X(logPageFileCouldNotBeRemoved, "could not be removed") \
    X(logPageFileRemovedPageLacksItNow, "removed - the page lacks it now") \
    X(logPagePasswordHashInvalidNobodyCanLogIn, "page password: its hash is not one - nobody can log in (screen code: Forgot the password)") \
    X(logPagePasswordState, "page password: %s") \
    X(logPagePasswordTurnedOffWithScreenCode, "page password turned off with the screen code") \
    X(logPersonalEventsLoadedFromFile, "Loaded %d personal events from %s") \
    X(logPersonalEventsSavedToFile, "Saved %d personal events to %s") \
    X(logPhysicalStatus, "Physical Status: %s") \
    X(logPictureAlreadyThere, "already there") \
    X(logPictureCachedInExtraMemory, "Cached BMP '%s' in PSRAM: %d x %d, %d frame(s) (%u bytes)%s") \
    X(logPictureLoadedOnRetry, "%s: loaded after %u failed tries (their reason passed)") \
    X(logPictureCouldNotBeOpened, "picture '%s' could not be opened (errno %d)") \
    X(logPictureCutShortNoColourMasks, "'%s' (%u bytes) is cut short: no colour masks") \
    X(logPictureCutShortNoCompressionField, "'%s' (%u bytes) is cut short: no compression field") \
    X(logPictureCutShortNoSizeInIt, "'%s' (%u bytes) is cut short: no picture size in it") \
    X(logPictureCutShortRowNotInIt, "picture '%s' (%u bytes) is cut short: row %d not in it (data at %u, %u bytes a row)") \
    X(logPictureCutShortRowUnreadable, "picture '%s' (%u bytes) is cut short: row %d of %d unreadable (data at %u, %u bytes a row)") \
    X(logPictureDownloadsReadFileMemoryCannotRebuildExactly, " - downloads read the file (memory can't rebuild it exactly)") \
    X(logPictureIsNotBmpFile, "'%s' (%u bytes) is not a BMP picture (it doesn't start with BM)") \
    X(logPictureShrunkForWindow, "Shrunk '%s' from %d to %d px high for the window") \
    X(logPictureStoredWithSizeDetails, "picture %s %s (%dx%d, %d frame(s), %u bytes)") \
    X(logPortalSetupNetworkName, "Portal Setup - SSID: %s") \
    X(logPrayerTimesFetchFailed, "Zmanim fetch failed: %s") \
    X(logPrayerTimesGapFillComplete, "Zmanim gap-fill complete.") \
    X(logPrayerTimesGapFillRequestedInBackgroundAfterMainFetch, "Zmanim gap-fill (chained after main fetch) requested in background.") \
    X(logPrayerTimesResult, "Zmanim result: %s") \
    X(logProcessingItemsFromJson, "Processing %u items from JSON...") \
    X(logProcessingNewMessageQueue, "update: Processing new message queue...") \
    X(logRawHebcalItem, "[Raw Hebcal Item] %s") \
    X(logRecoveredEventByTogglingAfterSunset, "Recovered event '%s' by toggling afterSunset to %s") \
    X(logRecycleBinEmptied, "recycle bin emptied (%d event(s))") \
    X(logRefusalNoType, "no type") \
    X(logRemovedEmptyFolder, "removed empty folder %s") \
    X(logRemovedFileNotInVersion, "removed %s (not in version %s)") \
    X(logRemovedPicturesNoEventUses, "removed %d picture(s) no event uses") \
    X(logRemovingPreviousFileFailedErrorNumber, "removing the previous file failed, errno ") \
    X(logRenameTo, "rename to") \
    X(logRenamingFileFailedErrorNumber, "renaming it failed, errno ") \
    X(logRequestFailedToAddressAfterMilliseconds, "%s (%d%s%s) to %s after %lld ms") \
    X(logRequestNoConnection, "no connection (no answer, refused, or the name not found)") \
    X(logRequestingPrayerTimesAddress, "Requesting Zmanim URL: %s") \
    X(logRestartReasonAfterQuietPeriod, "after the quiet period") \
    X(logRestartReasonBeforeBackup, "before backup") \
    X(logRestartReasonBeforeRestart, "before restart") \
    X(logRestoreAskedBy, "restore asked by %s: %u bytes") \
    X(logRestoreBackupParseErrorUploadRejected, "Restore-backup parse error - upload rejected") \
    X(logRestoreRefusedWithReason, "restore refused: %s") \
    X(logRetryingPrayerTimesGapFillRange, "Retrying Zmanim gap-fill (%s to %s)...") \
    X(logRoamScanCouldNotStart, "roam scan: could not start (signal %d dBm)") \
    X(logRoutesRegistered, "Routes registered.") \
    X(logRunningFirmwareStateUnreadableNoTrialWatched, "the running firmware's state unreadable (%s%s) - no trial watched") \
    X(logSaveRefusedBeforeItBeganNotEnoughRoom, "a save refused before it began: %u bytes needed, %u free") \
    X(logSaveWaitedForAnotherSaveOfSameFile, "save of %s waited %lld ms for another save of it") \
    X(logSavedChanges, "saved %s (%u change(s), %s)") \
    X(logSavedUpdateKeyNotAKeyReplacedByFirmwaresOwn, "the saved update key (%u characters, set by version %s) is not a key - replaced by the firmware's own") \
    X(logScreenBeginCalled, "-> begin()") \
    X(logScreenCodeState, "screen code: %s") \
    X(logScreenHardwareFailedScreenSimulated, "tried display HW. FAILED so Display is SIMULATED.") \
    X(logScreenPanelDidNotAnswer, "the panel did not answer") \
    X(logScreenStartDetails, "%s (SPI %u Hz, DC %d CS %d SCLK %d MOSI %d RST %d; heap %u, psram %u free)") \
    X(logScrollStateAlternatingLongItem, "  -> State -> ALT_SCROLL (long item)") \
    X(logScrollStateLoopingScroll, "State -> LOOPING_SCROLL") \
    X(logScrollStateLoopingSingleScroll, "  -> State -> LOOPING_SCROLL (SingleScroll)") \
    X(logScrollStateStaticShortItem, "  -> State -> STATIC (short item)") \
    X(logSecondUpdateRefusedAnotherBeingReceived, "a second update (%s, %u bytes) refused: another is being received (%u of %u bytes)") \
    X(logSecureConnectionLabel, ", TLS: ") \
    X(logServerSaysClockOffAskingAgainBeforeJump, "%s says the clock is off by %+.3f s - asking again before a jump") \
    X(logServiceSaid, "the service said \"") \
    X(logServingBackupFile, "Serving backup file...") \
    X(logSetMessageQueuedElementsForTransition, "setMessage: Queued %d new elements for transition.") \
    X(logSetStateCalledWithoutWifiLock, "setState(%d) called without WiFiLock held - state is unprotected here") \
    X(logSettingMinimumSecurityToWpa2, "Setting minimum security to WPA2-PSK.") \
    X(logSettingOutsideLimitsCorrected, "a setting outside its limits was corrected: %s") \
    X(logSettingsLoadedOk, "Config loaded OK") \
    X(logSettingsLoadedProjectAndNetworkName, "Config loaded. Project: %s, SSID: %s") \
    X(logSettingsOutsideLimitsCorrected, "settings read outside their limits, corrected: %s") \
    X(logSettingsSaved, "Config saved") \
    X(logSetupCompleteEnteringLoop, "Setup complete — entering loop") \
    X(logSetupModeTryingKnownNetworksAgain, "setup mode: trying the known networks again") \
    X(logSetupPageAddress, "the setup page's address: %s") \
    X(logSlowLoopTotalMicroseconds, "SLOW LOOP: total %u us") \
    X(logSlowStepTookMicroseconds, "SLOW STEP: %s took %u us") \
    X(logSoftAccessPointRefused, "softAP refused") \
    X(logStartingAccessPointSetupPortal, "Starting AP Setup Portal...") \
    X(logStartingSynchronizedAccessPoint, "Starting synchronized AP '%s' on channel %d") \
    X(logStartingTheScreenTitle, "Starting the screen") \
    X(logStartupBannerWithVersion, "=== JewishClock %s ===") \
    X(logStateAccessPointPortalFallback, "State: AP_PORTAL (Fallback)") \
    X(logStateRestartPending, "State: RESTART_PENDING") \
    X(logStateStaConnected, "State: STA_CONNECTED (IP: %s)") \
    X(logStateStaConnecting, "State: STA_CONNECTING (ms: %lld)") \
    X(logStillOpenInAnotherTask, ": still open in another task") \
    X(logTaskWatchdogArmedMainLoopTimeout, "Task watchdog armed: %u s timeout on main loop task") \
    X(logTextTooLongInFile, "Too long in a file: %s") \
    X(logTheMailService, "the mail service") \
    X(logThirdHolidayOnDayNotShown, "A third holiday on %s not shown: %s") \
    X(logTimeQuestionCouldNotBeHandedToNetworkTask, "the question could not be handed to lwIP (%s)") \
    X(logTimeReplyCameAfterTheWaitNotUsed, "A reply from %s came %lld ms after the question - after the wait (%lld ms): not used") \
    X(logTimeServerAnsweredWithoutTime, "it answered without a time") \
    X(logTimeServerUnknownProtocolVersion, "unknown NTP version ") \
    X(logTimeServerUnsureOfOwnTimeRootDistanceBefore, "the server is unsure of its own time (root distance ") \
    X(logTimeServersChangedNowUsing, "Servers changed - now using %s") \
    X(logTimeServiceReadyServerAndTimeZone, "Ready — server: %s (%d in the list), tz: %s") \
    X(logTimeShiftedBySeconds, "time shifted by %lld s") \
    X(logTimeZoneRuleUpdated, "Timezone updated (POSIX): %s") \
    X(logTimeZoneTableTitle, "tz table") \
    X(logTimeZoneTitle, "tz ") \
    X(logTimedOut, "timed out") \
    X(logTraceCalendarCacheLoaded, "[DataTrace] Cache LOADED: %d entries in manifest") \
    X(logTraceCalendarCacheSaved, "[DataTrace] Cache SAVED: %d entries in manifest") \
    X(logTraceCalendarCacheUnchangedNotWritten, "[DataTrace] Cache unchanged - not written") \
    X(logTraceMessage, "[Trace] %s") \
    X(logTraceParserCandleLighting, "[DataTrace] Parser -> Candles [%s]: %s") \
    X(logTraceParserDafYomi, "[DataTrace] Parser -> Daf [%s]: %s") \
    X(logTraceParserHavdalah, "[DataTrace] Parser -> Havdalah [%s]: %s") \
    X(logTraceParserHoliday, "[DataTrace] Parser -> Holiday [%s]: %s") \
    X(logTraceParserMishnaYomit, "[DataTrace] Parser -> Mishna [%s]: %s") \
    X(logTraceParserMonthBlessing, "[DataTrace] Parser -> Mevarchim [%s]: %s") \
    X(logTraceParserOmer, "[DataTrace] Parser -> Omer [%s]: %s") \
    X(logTraceParserWeeklyPortion, "[DataTrace] Parser -> Parasha [%s]: %s") \
    X(logTraceSyncTodayCalendarEmpty, "[DataTrace] syncToday: Manifest is EMPTY. Cannot sync.") \
    X(logTransitionLeftToRightComplete, "Transition (LTR) complete. scrollX: %d < -msgWidth: %d") \
    X(logTransitionRightToLeftComplete, "Transition (RTL) complete. scrollX: %d > winW: %d") \
    X(logTransitioningWifiState, "Transitioning state: %d -> %d") \
    X(logTrialFailureJoinedButNotStayedUp, "joined %u time(s), up %s of %s, never %s without a break") \
    X(logTrialFailureNeverJoinedNetwork, "never joined \"%s\" in %s (Wi-Fi status %d)") \
    X(logTwoTimeAnswersDisagreeNoJump, "%+.3f s, then %+.3f s - no jump") \
    X(logUpdateAvailableWhileRunning, "update %s available (running %s)") \
    X(logUpdateCheckResult, "update check: %s") \
    X(logUpdateDownloadEndedWithBytes, "download ended: %d (%u bytes of %u)") \
    X(logUpdateDownloadFailed, "update download failed: %s") \
    X(logUpdateDownloadStartedExpectedBytes, "download %s from %s, %u bytes expected") \
    X(logUpdateEmailNotSentAgainInMinutes, "update email not sent (%s) - again in %lld min") \
    X(logUpdateEmailNotTakenDropped, "update email not taken (%s) - dropped") \
    X(logUpdateEmailsConfirmedForThisClock, "update emails confirmed for this clock") \
    X(logUpdateEmailsStoppedElsewhere, "update emails stopped elsewhere (%s, %s)") \
    X(logUpdateEmailsStoppedInSettings, "update emails stopped in Settings") \
    X(logUpdateFeedAnswerNotReadable, "an answer not readable") \
    X(logUpdateFeedIsThereAgain, "the update feed is there again") \
    X(logUpdateFeedReleaseIsPreRelease, "a pre-release") \
    X(logUpdateFeedReleasePackageDetails, "feed: %s, package %s, %u bytes, %s") \
    X(logUpdateKeyNotUsableUpdatesRefusedUntilPasted, "update key not usable (%u characters, not a key) - updates are refused until one is pasted") \
    X(logUpdateKeyPastedInSettings, "update key %s pasted in Settings (was %s)") \
    X(logUpdateKeySetByVersion, "update key %s set by version %s") \
    X(logUpdatePackageReceivedRebootingIntoTrial, "package %s received: firmware + %u of its %u web files changed and waiting; rebooting into trial") \
    X(logWaitingRoomFullWhileFileCouldNotBeWritten, "waiting room full while the file could not be written") \
    X(logWaitingUpdateEmailUnreadableDropped, "the waiting update email unreadable - dropped") \
    X(logWarningLightSensorNotFound, "[WARN] Light sensor not found - automatic brightness holds the fixed level until it is found.") \
    X(logWebFilesBeingSentPutInPlaceAfter, "the web files that were being sent: put in place after %s") \
    X(logWebRequestRefusalCodeAndRoute, "web %d %s") \
    X(logWifiCredentialsLoadedForNetwork, "Loaded Wi-Fi credentials for SSID: %s") \
    X(logWifiGaveUpAfterAttemptsSetupModeMeanwhile, "%s after %d attempt(s), last reason %d %s (network \"%s\") - setup mode meanwhile") \
    X(logWifiPasswordUnreadableJoiningWithoutOne, "%s unreadable (%u characters, not hex pairs) - joining \"%s\" without one") \
    X(logWifiStateSummaryNumbers, "wifiMode=%d rssi=%d heap=%u discon=%u recon=%u apRebuild=%u mdnsRunning=%d") \
    X(logWifiStatusConnectFailed, "CONNECT_FAILED (4)") \
    X(logWifiStatusConnected, "CONNECTED (3)") \
    X(logWifiStatusConnectionLost, "CONNECTION_LOST (5)") \
    X(logWifiStatusDisconnected, "DISCONNECTED (6)") \
    X(logWifiStatusIdle, "IDLE (0)") \
    X(logWifiStatusNoNetworkAvailable, "NO_SSID_AVAIL (1)") \
    X(logWifiStatusNoWifiHardware, "NO_SHIELD (255)") \
    X(logWifiStatusScanCompleted, "SCAN_COMPLETED (2)") \
    X(logWifiStatusUnknown, "UNKNOWN (?)") \
    X(logWritingNewClockId, "writing a new id") \
    X(logWrongPagePasswordInARow, "wrong page password (%d in a row)") \
    X(logWrongScreenCode, "wrong screen code (%d)")

namespace Texts {

#define TEXT_CONST(name, text) constexpr const char* name = text;
SCREEN_TEXTS(TEXT_CONST)
ANSWER_TEXTS(TEXT_CONST)
LOG_TEXTS(TEXT_CONST)
#undef TEXT_CONST

// `tmpl` with each {} replaced by the next of `parts` (missing ones: "")
inline String fill(const char* tmpl, std::initializer_list<String> parts) {
    String out;
    auto it = parts.begin();
    for (const char* p = tmpl; *p; p++) {
        if (p[0] == '{' && p[1] == '}') { if (it != parts.end()) out += *it++; p++; }
        else out += *p;
    }
    return out;
}
inline String fill(const char* tmpl) { return fill(tmpl, {}); }
inline String fill(const char* tmpl, const String& a) { return fill(tmpl, { a }); }
inline String fill(const char* tmpl, const String& a, const String& b) { return fill(tmpl, { a, b }); }
inline String fill(const char* tmpl, const String& a, const String& b, const String& c) { return fill(tmpl, { a, b, c }); }

// {"noInternet": "No internet!", ...} - the whole list (GET /api/texts, --texts)
inline void toJson(JsonDocument& doc) {
#define TEXT_JSON(name, text) doc[#name] = text;
    SCREEN_TEXTS(TEXT_JSON)
    ANSWER_TEXTS(TEXT_JSON)
    LOG_TEXTS(TEXT_JSON)
#undef TEXT_JSON
}

}  // namespace Texts
