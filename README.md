# CatGenie A.I. for Home Assistant

![logo](https://raw.githubusercontent.com/appkins/hass-catgenie/main/img/logo.png)

A Home Assistant custom integration for CatGenie A.I. self-washing litter boxes.

## Installation

### HACS

1. In [HACS](https://hacs.xyz/), open the menu and choose **Custom repositories**.
2. Add `https://github.com/appkins/hass-catgenie` with the type **Integration**.
3. Install **CatGenie A.I. by Petnovations** and restart Home Assistant.

New releases then show up as updates in Home Assistant.

### Manual

Copy the `custom_components/petnovations` folder into the `custom_components`
folder of your Home Assistant configuration and restart Home Assistant.

## Setup

Go to **Settings > Devices & services > Add integration** and pick **CatGenie**.
Log in with the phone number of your CatGenie account and the code sent to it by
SMS. Alternatively, enter a refresh token captured from the app.
