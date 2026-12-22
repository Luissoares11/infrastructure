//! Machine pictures, compiled into the binary so the app does not depend on the project folder.
//! Thumbnails are 560px (cards and detail); icons are 96px (sidebar).

pub fn thumb(id: &str) -> Option<&'static [u8]> {
    Some(match id {
        "pi" => include_bytes!("../assets/machines/thumbs/pi.png"),
        "proxmox" => include_bytes!("../assets/machines/thumbs/proxmox.png"),
        "storage" => include_bytes!("../assets/machines/thumbs/storage.png"),
        "jellyfin" => include_bytes!("../assets/machines/thumbs/jellyfin.png"),
        "edith" => include_bytes!("../assets/machines/thumbs/edith.png"),
        "minecraft" => include_bytes!("../assets/machines/thumbs/minecraft.png"),
        _ => return None,
    })
}

pub fn icon(id: &str) -> Option<&'static [u8]> {
    Some(match id {
        "pi" => include_bytes!("../assets/machines/icons/pi.png"),
        "proxmox" => include_bytes!("../assets/machines/icons/proxmox.png"),
        "storage" => include_bytes!("../assets/machines/icons/storage.png"),
        "jellyfin" => include_bytes!("../assets/machines/icons/jellyfin.png"),
        "edith" => include_bytes!("../assets/machines/icons/edith.png"),
        "minecraft" => include_bytes!("../assets/machines/icons/minecraft.png"),
        _ => return None,
    })
}
