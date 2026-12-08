#import <Foundation/Foundation.h>
#import <UserNotifications/UserNotifications.h>
#include <stdbool.h>

typedef void (*HAApprovalCallback)(const char *);
typedef void (*HAPermissionCallback)(void *, bool);

@interface HAApprovalDelegate : NSObject <UNUserNotificationCenterDelegate>
@property (nonatomic, assign) HAApprovalCallback callback;
@end

@implementation HAApprovalDelegate

- (void)userNotificationCenter:(UNUserNotificationCenter *)center
       willPresentNotification:(UNNotification *)notification
         withCompletionHandler:(void (^)(UNNotificationPresentationOptions))completion {
    (void)center;
    (void)notification;
    completion(UNNotificationPresentationOptionBanner | UNNotificationPresentationOptionList);
}

- (void)userNotificationCenter:(UNUserNotificationCenter *)center
didReceiveNotificationResponse:(UNNotificationResponse *)response
         withCompletionHandler:(void (^)(void))completion {
    if ([response.actionIdentifier isEqualToString:UNNotificationDefaultActionIdentifier]) {
        NSString *key = response.notification.request.identifier;
        if (self.callback && key.UTF8String) {
            self.callback(key.UTF8String);
        }
        [center removeDeliveredNotificationsWithIdentifiers:@[key]];
    }
    completion();
}
@end

static HAApprovalDelegate *approval_delegate;
static UNUserNotificationCenter *notification_center;

bool ha_initialize_notifications(HAApprovalCallback callback) {
    @autoreleasepool {
        if (NSBundle.mainBundle.bundleIdentifier.length == 0) {
            return false;
        }
        @try {
            notification_center = UNUserNotificationCenter.currentNotificationCenter;
            approval_delegate = [HAApprovalDelegate new];
            approval_delegate.callback = callback;
            notification_center.delegate = approval_delegate;
            return notification_center != nil;
        } @catch (NSException *exception) {
            (void)exception;
            return false;
        }
    }
}

void ha_request_notifications(void *context, HAPermissionCallback callback) {
    @autoreleasepool {
        if (notification_center == nil) {
            callback(context, false);
            return;
        }
        @try {
            [notification_center requestAuthorizationWithOptions:(UNAuthorizationOptionAlert | UNAuthorizationOptionSound)
                                               completionHandler:^(BOOL granted, NSError *error) {
                callback(context, granted && error == nil);
            }];
        } @catch (NSException *exception) {
            (void)exception;
            callback(context, false);
        }
    }
}

void ha_send_approval_notice(const char *identifier) {
    @autoreleasepool {
        if (notification_center == nil) {
            return;
        }
        NSString *key = [NSString stringWithUTF8String:identifier];
        if (key == nil) {
            return;
        }
        UNMutableNotificationContent *notice = [UNMutableNotificationContent new];
        notice.title = @"Human Agent";
        notice.body = @"有待确认的操作";
        notice.sound = UNNotificationSound.defaultSound;
        UNNotificationRequest *request = [UNNotificationRequest requestWithIdentifier:key content:notice trigger:nil];
        [notification_center addNotificationRequest:request withCompletionHandler:nil];
    }
}
