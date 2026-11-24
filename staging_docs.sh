#! /bin/sh
zip -r docs.zip docs/
scp docs.zip api_wedding_rsvp:~/docs.zip
ssh api_wedding_rsvp "yes | unzip docs.zip"
rm docs.zip