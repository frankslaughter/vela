#!/bin/sh
# Builds the TestFlight archive of the phone app, its widget, and the Watch app, and exports it
# for App Store Connect.
#
#   ios/archive.sh                 # ios/build/Vela.xcarchive and ios/build/Vela.ipa
#   ios/archive.sh --upload        # the same, then uploads to App Store Connect from this Mac
#
# Needs the Apple ID of the team in Xcode (Settings > Accounts), with a distribution certificate;
# -allowProvisioningUpdates lets Xcode make the profiles. The build number is the count of commits,
# so every upload is newer than the last. The version is MARKETING_VERSION in project.yml.
#
# Without --upload, the .ipa goes up with Transporter, or:
#   xcrun altool --upload-app -f ios/build/Vela.ipa -t ios --apiKey KEY --apiIssuer ISSUER
# Then in App Store Connect > TestFlight, add the crew's Apple IDs as internal testers; each phone
# gets the TestFlight app and the invitation. New builds install from TestFlight on the phone.

set -e
cd "$(dirname "$0")"
[ project.yml -nt Vela.xcodeproj/project.pbxproj ] && xcodegen generate
BUILD=$(git rev-list --count HEAD)
DEST=export
[ "$1" = "--upload" ] && DEST=upload
mkdir -p build
cat > build/ExportOptions.plist <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>$DEST</string>
  <key>teamID</key><string>N2AAKXA567</string>
  <key>uploadSymbols</key><true/>
</dict>
</plist>
PLIST
xcodebuild -project Vela.xcodeproj -scheme Vela -configuration Release -destination 'generic/platform=iOS' \
    -archivePath build/Vela.xcarchive CURRENT_PROJECT_VERSION="$BUILD" -allowProvisioningUpdates archive | tail -3
xcodebuild -exportArchive -archivePath build/Vela.xcarchive -exportOptionsPlist build/ExportOptions.plist \
    -exportPath build -allowProvisioningUpdates | tail -3
echo "Build $BUILD: build/Vela.xcarchive$([ "$DEST" = export ] && echo ' and build/Vela.ipa, ready to upload' || echo ', uploaded to App Store Connect')"
