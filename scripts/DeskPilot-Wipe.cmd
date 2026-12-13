@echo off
title DeskPilot wipe
rem Stops every DeskPilot server and deletes its step log, screenshots and audit log.
rem Add --all to also delete the issues log, routines and the agent browser logins.
deskpilot wipe %*
echo.
pause
