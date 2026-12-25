'use strict';
const MANIFEST = 'flutter-app-manifest';
const TEMP = 'flutter-temp-cache';
const CACHE_NAME = 'flutter-app-cache';

const RESOURCES = {"favicon.png": "5dcef449791fa27946b3d35ad8803796",
"canvaskit/chromium/canvaskit.js.symbols": "193deaca1a1424049326d4a91ad1d88d",
"canvaskit/chromium/canvaskit.js": "5e27aae346eee469027c80af0751d53d",
"canvaskit/chromium/canvaskit.wasm": "24c77e750a7fa6d474198905249ff506",
"canvaskit/skwasm_heavy.js.symbols": "3c01ec03b5de6d62c34e17014d1decd3",
"canvaskit/canvaskit.js.symbols": "58832fbed59e00d2190aa295c4d70360",
"canvaskit/skwasm.js": "1ef3ea3a0fec4569e5d531da25f34095",
"canvaskit/skwasm.wasm": "264db41426307cfc7fa44b95a7772109",
"canvaskit/skwasm.js.symbols": "0088242d10d7e7d6d2649d1fe1bda7c1",
"canvaskit/skwasm_heavy.wasm": "8034ad26ba2485dab2fd49bdd786837b",
"canvaskit/canvaskit.js": "140ccb7d34d0a55065fbd422b843add6",
"canvaskit/skwasm_heavy.js": "413f5b2b2d9345f37de148e2544f584f",
"canvaskit/canvaskit.wasm": "07b9f5853202304d3b0749d9306573cc",
"version.json": "a26f234ced8821beb194b7b42fd02f45",
"flutter_bootstrap.js": "79d83b0b77c5de881859ac43308d208f",
"assets/NOTICES": "588101c582b89939d9e451574614cf1c",
"assets/packages/pdfrx/assets/pdfium.wasm": "70a0620e6434254fcb5b1f770db50bc6",
"assets/packages/pdfrx/assets/pdfium_client.js": "9ef7c314155dc36c966ef89df070dfd2",
"assets/packages/pdfrx/assets/pdfium_worker.js": "5343e0f742afb6d7b63a9e3d178bc729",
"assets/packages/feature_assistant/assets/mark_lime.png": "fd565b09a6aca4ff3f2862638ccc1a36",
"assets/packages/feature_assistant/assets/fluent/sparkles_3d.png": "be94062001d7fdd7f817c48c53aafc07",
"assets/packages/feature_assistant/assets/fluent/light_bulb_3d.png": "c5ab840d4b286fe8a846f70b636252d5",
"assets/packages/feature_assistant/assets/fluent/LICENSE.txt": "d4a904ca135bb7bc912156fee12726f0",
"assets/packages/feature_assistant/assets/fluent/memo_3d.png": "06db0a334dd2b500b35a0db5e27a0979",
"assets/packages/feature_assistant/assets/fluent/spiral_calendar_3d.png": "f6e93aa6b19a5a98a58baea668a832d6",
"assets/packages/feature_assistant/assets/fluent/robot_3d.png": "9da99d891926a6df22cbd14749800d33",
"assets/packages/feature_assistant/assets/fluent/red_question_mark_3d.png": "e14078904d0e78688c3d83aee195e4cc",
"assets/packages/feature_assistant/assets/fluent/open_book_3d.png": "a5997401b7f875b8087f15896077ec93",
"assets/packages/feature_more/assets/brand/app_mark.png": "a2a97ad1e0d5baba139f4601be826c4a",
"assets/packages/feature_more/assets/emoji/headphone_3d.png": "c781c3423f9fdc685e304f9fd912b54c",
"assets/packages/feature_more/assets/emoji/bell_3d.png": "093b5627f9f0b020a27ab8ab1e2420f6",
"assets/packages/feature_more/assets/emoji/information_3d.png": "0e92f5da9c32e84fbc8149b7c00c289d",
"assets/packages/feature_more/assets/emoji/gear_3d.png": "78187ff23ed81fe9b301858d336622ca",
"assets/packages/feature_more/assets/emoji/LICENSE.txt": "d4a904ca135bb7bc912156fee12726f0",
"assets/packages/feature_library/assets/catalog/booklets.json": "690e5aca4468bea4cf3cbaaefb6e70d8",
"assets/packages/feature_library/assets/icons/cloud_upload_3d.png": "e43547d1bca9f211cc82f6f61134b98b",
"assets/packages/feature_library/assets/icons/folder_3d.png": "fc403644d388d5fe1f6bd0d1c8795bca",
"assets/packages/feature_community/assets/emoji/speech_balloon_3d.png": "d6160504e3e4228aaca3a7af6f755cac",
"assets/packages/feature_community/assets/emoji/busts_in_silhouette_3d.png": "7b2a5de0550106e4fc12f1a6c81097d7",
"assets/packages/feature_community/assets/emoji/LICENSE.txt": "d4a904ca135bb7bc912156fee12726f0",
"assets/packages/feature_community/assets/emoji/left_speech_bubble_3d.png": "05a9908b28f2388e8cd1ffabbe3f10bf",
"assets/packages/feature_community/assets/emoji/graduation_cap_3d.png": "85eba3709d697b98c3699ab16702b3a3",
"assets/packages/feature_community/assets/emoji/red_question_mark_3d.png": "e14078904d0e78688c3d83aee195e4cc",
"assets/packages/cupertino_icons/assets/CupertinoIcons.ttf": "33b7d9392238c04c131b6ce224e13711",
"assets/FontManifest.json": "5c3f4d3506aaf4ab0b5695db40f9a0a2",
"assets/shaders/ink_sparkle.frag": "ecc85a2e95f5e9f53123dcaf8cb9b6ce",
"assets/fonts/MaterialIcons-Regular.otf": "fff3540a83a24662644721d90a109ac4",
"assets/AssetManifest.json": "f368089c35a61b464452e35d609d1134",
"assets/assets/fonts/Doran-Bold.ttf": "3afed6a8ad2ff3216c53458c9214aa05",
"assets/assets/fonts/NOTICE.md": "a7da18db0efe3b96bdf2b7733f2c5321",
"assets/assets/fonts/Zain-Bold.ttf": "21bac6ef18d1c9a365c33f868177a805",
"assets/assets/fonts/Zain-Regular.ttf": "753a99c9bae48509cfc1db09b50ff33c",
"assets/assets/fonts/Doran-ExtraBold.ttf": "7cc8e2743747d7e45d82aeee06a1b118",
"assets/assets/emoji/books.png": "f0919b5b759d6e8f821a12c87427155e",
"assets/assets/emoji/trophy.png": "6d8f77d7e8b9dd2363db34d51d7bc3fe",
"assets/assets/emoji/calendar.png": "3bf1850335c15d6939e9f09e7cfa40c6",
"assets/assets/emoji/bullseye.png": "0d612cae33485e451f063800eebb0bcd",
"assets/assets/emoji/busts_in_silhouette.png": "7b2a5de0550106e4fc12f1a6c81097d7",
"assets/assets/emoji/graduation_cap.png": "85eba3709d697b98c3699ab16702b3a3",
"assets/assets/emoji/closed_book.png": "470eafdce7265558f042c3546146cd6d",
"assets/assets/emoji/file_folder.png": "27059a05e6670d29cf1cd6b5ca73aafe",
"assets/assets/emoji/high_voltage.png": "828e5c7d4f55ece6d716438b4aebefad",
"assets/assets/emoji/check_mark_button.png": "c6cf5765c254832c5986eedbd2bee895",
"assets/assets/emoji/sparkles.png": "be94062001d7fdd7f817c48c53aafc07",
"assets/AssetManifest.bin": "58f5537543e1487683fe5d8589fa128e",
"assets/AssetManifest.bin.json": "53e6c70e7c21f9f2124058a36e22dbf5",
"index.html": "0ced67647aa464ab9d20cebcd4c9e950",
"/": "0ced67647aa464ab9d20cebcd4c9e950",
"manifest.json": "31121c151462d4b8b9f4fb71c9d7ec41",
"main.dart.js": "eb863d132f7ebc52fbaa8947d2e38543",
"icons/Icon-192.png": "ac9a721a12bbc803b44f645561ecb1e1",
"icons/Icon-maskable-512.png": "301a7604d45b3e739efc881eb04896ea",
"icons/Icon-maskable-192.png": "c457ef57daa1d16f64b27b786ec2ea3c",
"icons/Icon-512.png": "96e752610906ba2a93c65f8abe1645f1",
"flutter.js": "888483df48293866f9f41d3d9274a779"};
// The application shell files that are downloaded before a service worker can
// start.
const CORE = ["main.dart.js",
"index.html",
"flutter_bootstrap.js",
"assets/AssetManifest.bin.json",
"assets/FontManifest.json"];

// During install, the TEMP cache is populated with the application shell files.
self.addEventListener("install", (event) => {
  self.skipWaiting();
  return event.waitUntil(
    caches.open(TEMP).then((cache) => {
      return cache.addAll(
        CORE.map((value) => new Request(value, {'cache': 'reload'})));
    })
  );
});
// During activate, the cache is populated with the temp files downloaded in
// install. If this service worker is upgrading from one with a saved
// MANIFEST, then use this to retain unchanged resource files.
self.addEventListener("activate", function(event) {
  return event.waitUntil(async function() {
    try {
      var contentCache = await caches.open(CACHE_NAME);
      var tempCache = await caches.open(TEMP);
      var manifestCache = await caches.open(MANIFEST);
      var manifest = await manifestCache.match('manifest');
      // When there is no prior manifest, clear the entire cache.
      if (!manifest) {
        await caches.delete(CACHE_NAME);
        contentCache = await caches.open(CACHE_NAME);
        for (var request of await tempCache.keys()) {
          var response = await tempCache.match(request);
          await contentCache.put(request, response);
        }
        await caches.delete(TEMP);
        // Save the manifest to make future upgrades efficient.
        await manifestCache.put('manifest', new Response(JSON.stringify(RESOURCES)));
        // Claim client to enable caching on first launch
        self.clients.claim();
        return;
      }
      var oldManifest = await manifest.json();
      var origin = self.location.origin;
      for (var request of await contentCache.keys()) {
        var key = request.url.substring(origin.length + 1);
        if (key == "") {
          key = "/";
        }
        // If a resource from the old manifest is not in the new cache, or if
        // the MD5 sum has changed, delete it. Otherwise the resource is left
        // in the cache and can be reused by the new service worker.
        if (!RESOURCES[key] || RESOURCES[key] != oldManifest[key]) {
          await contentCache.delete(request);
        }
      }
      // Populate the cache with the app shell TEMP files, potentially overwriting
      // cache files preserved above.
      for (var request of await tempCache.keys()) {
        var response = await tempCache.match(request);
        await contentCache.put(request, response);
      }
      await caches.delete(TEMP);
      // Save the manifest to make future upgrades efficient.
      await manifestCache.put('manifest', new Response(JSON.stringify(RESOURCES)));
      // Claim client to enable caching on first launch
      self.clients.claim();
      return;
    } catch (err) {
      // On an unhandled exception the state of the cache cannot be guaranteed.
      console.error('Failed to upgrade service worker: ' + err);
      await caches.delete(CACHE_NAME);
      await caches.delete(TEMP);
      await caches.delete(MANIFEST);
    }
  }());
});
// The fetch handler redirects requests for RESOURCE files to the service
// worker cache.
self.addEventListener("fetch", (event) => {
  if (event.request.method !== 'GET') {
    return;
  }
  var origin = self.location.origin;
  var key = event.request.url.substring(origin.length + 1);
  // Redirect URLs to the index.html
  if (key.indexOf('?v=') != -1) {
    key = key.split('?v=')[0];
  }
  if (event.request.url == origin || event.request.url.startsWith(origin + '/#') || key == '') {
    key = '/';
  }
  // If the URL is not the RESOURCE list then return to signal that the
  // browser should take over.
  if (!RESOURCES[key]) {
    return;
  }
  // If the URL is the index.html, perform an online-first request.
  if (key == '/') {
    return onlineFirst(event);
  }
  event.respondWith(caches.open(CACHE_NAME)
    .then((cache) =>  {
      return cache.match(event.request).then((response) => {
        // Either respond with the cached resource, or perform a fetch and
        // lazily populate the cache only if the resource was successfully fetched.
        return response || fetch(event.request).then((response) => {
          if (response && Boolean(response.ok)) {
            cache.put(event.request, response.clone());
          }
          return response;
        });
      })
    })
  );
});
self.addEventListener('message', (event) => {
  // SkipWaiting can be used to immediately activate a waiting service worker.
  // This will also require a page refresh triggered by the main worker.
  if (event.data === 'skipWaiting') {
    self.skipWaiting();
    return;
  }
  if (event.data === 'downloadOffline') {
    downloadOffline();
    return;
  }
});
// Download offline will check the RESOURCES for all files not in the cache
// and populate them.
async function downloadOffline() {
  var resources = [];
  var contentCache = await caches.open(CACHE_NAME);
  var currentContent = {};
  for (var request of await contentCache.keys()) {
    var key = request.url.substring(origin.length + 1);
    if (key == "") {
      key = "/";
    }
    currentContent[key] = true;
  }
  for (var resourceKey of Object.keys(RESOURCES)) {
    if (!currentContent[resourceKey]) {
      resources.push(resourceKey);
    }
  }
  return contentCache.addAll(resources);
}
// Attempt to download the resource online before falling back to
// the offline cache.
function onlineFirst(event) {
  return event.respondWith(
    fetch(event.request).then((response) => {
      return caches.open(CACHE_NAME).then((cache) => {
        cache.put(event.request, response.clone());
        return response;
      });
    }).catch((error) => {
      return caches.open(CACHE_NAME).then((cache) => {
        return cache.match(event.request).then((response) => {
          if (response != null) {
            return response;
          }
          throw error;
        });
      });
    })
  );
}
