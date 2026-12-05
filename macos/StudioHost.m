#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

@interface StudioHost : NSObject <NSApplicationDelegate, NSWindowDelegate, WKUIDelegate,
                                  WKNavigationDelegate, WKDownloadDelegate>
@property(nonatomic, strong) NSURL *studioURL;
@property(nonatomic, strong) NSWindow *window;
@property(nonatomic, strong) NSURL *downloadDirectory;
@property(nonatomic, strong) NSURL *stagingDirectory;
@property(nonatomic, strong) NSMapTable<WKDownload *, NSURL *> *downloads;
@property(nonatomic) int result;
@end

@implementation StudioHost

- (void)stop {
    [NSApp stop:nil];
    // Wake the AppKit loop when called from a WebKit callback.
    [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined
                                        location:NSZeroPoint modifierFlags:0 timestamp:0
                                    windowNumber:0 context:nil subtype:0 data1:0 data2:0]
             atStart:YES];
}

- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)application {
    [self stop];
    return NSTerminateCancel;
}

- (void)windowWillClose:(NSNotification *)notification {
    [self stop];
}

- (BOOL)isStudioURL:(NSURL *)url {
    return [url.scheme isEqualToString:self.studioURL.scheme] &&
           [url.host isEqualToString:self.studioURL.host] &&
           [url.port isEqualToNumber:self.studioURL.port];
}

- (void)webView:(WKWebView *)webView decidePolicyForNavigationAction:(WKNavigationAction *)action
 decisionHandler:(void (^)(WKNavigationActionPolicy))decision {
    NSURL *url = action.request.URL;
    if ([self isStudioURL:url]) {
        decision(action.shouldPerformDownload ? WKNavigationActionPolicyDownload
                                              : WKNavigationActionPolicyAllow);
        return;
    }
    if (action.navigationType == WKNavigationTypeLinkActivated &&
        ([url.scheme isEqualToString:@"https"] || [url.scheme isEqualToString:@"http"])) {
        [NSWorkspace.sharedWorkspace openURL:url];
    }
    decision(WKNavigationActionPolicyCancel);
}

- (WKWebView *)webView:(WKWebView *)webView createWebViewWithConfiguration:(WKWebViewConfiguration *)configuration
   forNavigationAction:(WKNavigationAction *)action windowFeatures:(WKWindowFeatures *)features {
    if ([self isStudioURL:action.request.URL]) {
        [webView loadRequest:action.request];
    }
    return nil;
}

- (void)webView:(WKWebView *)webView decidePolicyForNavigationResponse:(WKNavigationResponse *)response
 decisionHandler:(void (^)(WKNavigationResponsePolicy))decision {
    NSHTTPURLResponse *http = (NSHTTPURLResponse *)response.response;
    NSString *disposition = [http valueForHTTPHeaderField:@"Content-Disposition"].lowercaseString;
    decision([disposition hasPrefix:@"attachment"] || !response.canShowMIMEType
             ? WKNavigationResponsePolicyDownload : WKNavigationResponsePolicyAllow);
}

- (void)webView:(WKWebView *)webView navigationAction:(WKNavigationAction *)action
 didBecomeDownload:(WKDownload *)download {
    download.delegate = self;
}

- (void)webView:(WKWebView *)webView navigationResponse:(WKNavigationResponse *)response
 didBecomeDownload:(WKDownload *)download {
    download.delegate = self;
}

- (void)download:(WKDownload *)download decideDestinationUsingResponse:(NSURLResponse *)response
 suggestedFilename:(NSString *)filename completionHandler:(void (^)(NSURL *))completion {
    // Drain the HTTP response before asking where to save. A save sheet can
    // stay open longer than the local server's connection timeout.
    NSFileManager *files = NSFileManager.defaultManager;
    NSURL *folder = [self.stagingDirectory URLByAppendingPathComponent:NSUUID.UUID.UUIDString isDirectory:YES];
    NSError *error = nil;
    if (![files createDirectoryAtURL:folder withIntermediateDirectories:YES attributes:nil error:&error]) {
        completion(nil);
        [self showError:error];
        return;
    }
    NSString *name = filename.lastPathComponent;
    if (!name.length || [@[@".", @"..", @"/"] containsObject:name]) name = @"TrackWorm-export";
    NSURL *staged = [folder URLByAppendingPathComponent:name];
    [self.downloads setObject:staged forKey:download];
    completion(staged);
}

- (void)downloadDidFinish:(WKDownload *)download {
    NSURL *staged = [self.downloads objectForKey:download];
    [self.downloads removeObjectForKey:download];
    if (!staged) return;
    NSSavePanel *panel = NSSavePanel.savePanel;
    panel.title = @"保存 TrackWorm 导出";
    panel.nameFieldStringValue = staged.lastPathComponent;
    panel.directoryURL = self.downloadDirectory;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse result) {
        NSFileManager *files = NSFileManager.defaultManager;
        if (result == NSModalResponseOK) {
            NSURL *destination = panel.URL;
            self.downloadDirectory = destination.URLByDeletingLastPathComponent;
            NSError *error = nil;
            if ([files fileExistsAtPath:destination.path]) {
                NSURL *folder = [files URLForDirectory:NSItemReplacementDirectory inDomain:NSUserDomainMask
                                        appropriateForURL:destination create:YES error:&error];
                if (folder) {
                    NSURL *replacement = [folder URLByAppendingPathComponent:destination.lastPathComponent];
                    if ([files moveItemAtURL:staged toURL:replacement error:&error]) {
                        [files replaceItemAtURL:destination withItemAtURL:replacement backupItemName:nil
                                       options:0 resultingItemURL:NULL error:&error];
                    }
                    [files removeItemAtURL:folder error:NULL];
                }
            } else {
                [files moveItemAtURL:staged toURL:destination error:&error];
            }
            if (error) [self showError:error];
        }
        [files removeItemAtURL:staged.URLByDeletingLastPathComponent error:NULL];
    }];
}

- (void)download:(WKDownload *)download didFailWithError:(NSError *)error resumeData:(NSData *)resumeData {
    NSURL *staged = [self.downloads objectForKey:download];
    [self.downloads removeObjectForKey:download];
    if (staged) [NSFileManager.defaultManager removeItemAtURL:staged.URLByDeletingLastPathComponent error:NULL];
    if (error.code == NSURLErrorCancelled && [error.domain isEqualToString:NSURLErrorDomain]) return;
    [self showError:error];
}

- (void)showError:(NSError *)error {
    NSAlert *alert = [NSAlert alertWithError:error];
    [alert beginSheetModalForWindow:self.window completionHandler:nil];
}

- (void)webView:(WKWebView *)webView runOpenPanelWithParameters:(WKOpenPanelParameters *)parameters
 initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSArray<NSURL *> *))completion {
    NSOpenPanel *panel = NSOpenPanel.openPanel;
    panel.canChooseDirectories = parameters.allowsDirectories;
    panel.canChooseFiles = !parameters.allowsDirectories;
    panel.allowsMultipleSelection = parameters.allowsMultipleSelection;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse result) {
        completion(result == NSModalResponseOK ? panel.URLs : nil);
    }];
}

- (void)webView:(WKWebView *)webView didFailProvisionalNavigation:(WKNavigation *)navigation
      withError:(NSError *)error {
    if (error.code == NSURLErrorCancelled || webView.URL) return;
    NSLog(@"TrackWorm could not open the local studio: %@", error);
    self.result = 1;
    [self.window close];
}

@end

static void installMenu(void) {
    NSMenu *mainMenu = [NSMenu new];
    NSMenu *application = [[NSMenu alloc] initWithTitle:@"TrackWorm"];
    [application addItemWithTitle:@"Quit TrackWorm" action:@selector(terminate:) keyEquivalent:@"q"];
    NSMenuItem *appItem = [mainMenu addItemWithTitle:@"" action:nil keyEquivalent:@""];
    appItem.submenu = application;

    NSMenu *edit = [[NSMenu alloc] initWithTitle:@"Edit"];
    [edit addItemWithTitle:@"Undo" action:@selector(undo:) keyEquivalent:@"z"];
    NSMenuItem *redo = [edit addItemWithTitle:@"Redo" action:@selector(redo:) keyEquivalent:@"z"];
    redo.keyEquivalentModifierMask = NSEventModifierFlagCommand | NSEventModifierFlagShift;
    [edit addItem:NSMenuItem.separatorItem];
    [edit addItemWithTitle:@"Cut" action:@selector(cut:) keyEquivalent:@"x"];
    [edit addItemWithTitle:@"Copy" action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:@"Paste" action:@selector(paste:) keyEquivalent:@"v"];
    [edit addItemWithTitle:@"Select All" action:@selector(selectAll:) keyEquivalent:@"a"];
    [mainMenu addItemWithTitle:@"" action:nil keyEquivalent:@""].submenu = edit;
    NSApp.mainMenu = mainMenu;
}

__attribute__((visibility("default")))
int trackworm_run_window(const char *address) {
    @autoreleasepool {
        if (!NSThread.isMainThread) return 1;
        StudioHost *host = [StudioHost new];
        host.studioURL = [NSURL URLWithString:[NSString stringWithUTF8String:address]];
        if (!host.studioURL) return 1;
        host.stagingDirectory = [[NSURL fileURLWithPath:NSTemporaryDirectory() isDirectory:YES]
                                 URLByAppendingPathComponent:[@"TrackWorm-" stringByAppendingString:NSUUID.UUID.UUIDString]
                                 isDirectory:YES];
        host.downloads = NSMapTable.strongToStrongObjectsMapTable;
        host.downloadDirectory = [NSFileManager.defaultManager URLsForDirectory:NSDownloadsDirectory
                                                                     inDomains:NSUserDomainMask].firstObject;
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
        NSApp.delegate = host;
        installMenu();

        NSRect available = NSScreen.mainScreen.visibleFrame;
        NSRect frame = NSMakeRect(0, 0, MIN(1360, NSWidth(available) * .9),
                                       MIN(900, NSHeight(available) * .9));
        NSWindow *window = [[NSWindow alloc] initWithContentRect:frame
                             styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                                       NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable
                               backing:NSBackingStoreBuffered defer:NO];
        host.window = window;
        window.delegate = host;
        window.releasedWhenClosed = NO;
        window.title = @"TrackWorm";
        window.contentMinSize = NSMakeSize(660, 480);
        [window center];

        WKWebView *webView = [[WKWebView alloc] initWithFrame:window.contentView.bounds];
        webView.UIDelegate = host;
        webView.navigationDelegate = host;
        window.contentView = webView;
        [webView loadRequest:[NSURLRequest requestWithURL:host.studioURL]];
        [window makeKeyAndOrderFront:nil];
        [NSApp activateIgnoringOtherApps:YES];
        [NSApp run];
        NSApp.delegate = nil;
        [NSFileManager.defaultManager removeItemAtURL:host.stagingDirectory error:NULL];
        return host.result;
    }
}
