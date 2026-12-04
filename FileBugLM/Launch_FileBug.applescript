on run
	set appPath to POSIX path of (path to me)
	set scriptDir to do shell script "dirname " & quoted form of appPath
	set startScript to scriptDir & "/start_dashboard.sh"
	set targetPort to do shell script "cd " & quoted form of scriptDir & " && [ -f .env ] && set -a && source .env && set +a; echo \"${FILEBUG_PORT:-8000}\""

	tell application "Terminal"
		activate
		do script quoted form of startScript
	end tell

	delay 2
	open location "http://127.0.0.1:" & targetPort
end run
